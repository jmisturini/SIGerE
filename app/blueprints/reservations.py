from flask import Blueprint, render_template, redirect, url_for, flash, abort, request, jsonify
from flask_login import login_required, current_user
from contextlib import ExitStack
from sqlalchemy import select, update
from sqlalchemy.exc import InvalidRequestError
from app.models import (Reservation, Classroom, User, Course, Subject, Holiday,
                        NotificationGroup, ReservationNotificationConfig)
from app.forms import ReservationForm, _PADRAO_TEXTO
from app.extensions import db
from app.unity_context import current_unity_id
from datetime import date, datetime, time, timedelta
from app.permissions import require_permission, require_permission_or_owner
# Regras e gravação protegida contra condição de corrida vivem no serviço
# central — mantidos aqui por re-export para compatibilidade.
from app.services.scheduling import (check_conflict, check_schedule_restrictions,
                                     check_teacher_conflict, slot_locks,
                                     teacher_exceeds_daily_limit, teacher_locks,
                                     TEACHER_DAILY_RESERVATION_LIMIT,
                                     MAX_REPEAT_RANGE_DAYS)
from app.services.notifications import (notificar_sobrecarga_professor,
                                        notificar_mudanca_status,
                                        notificar_exclusao)
from app.services.share import build_reservation_share_texts

RESERVATIONS_PER_PAGE = 25

bp = Blueprint('reservations', __name__, url_prefix='/reservations')

def _teachers_for_current_unity():
    """Professores da unidade ativa (contas globais sem unidade também aparecem)."""
    uid = current_unity_id()
    return User.query.filter(
        User.is_active_user == True,
        ((User.profile_type == 'teacher') | (User.is_teacher == True)),
        User.escopo_unidade(uid)
    ).order_by(User.full_name).all()

def _teachers_para_formulario(reservation=None):
    """Opções de docente do formulário de reserva: no fluxo de professor
    (reservation:create_pending) o usuário designa apenas a si mesmo — a
    lista completa da unidade vale para gestores e demais perfis. Na edição,
    o docente atual da reserva permanece na lista para reservas antigas
    designadas a terceiros não perderem a designação ao regravar."""
    teachers = _teachers_for_current_unity()
    # Permissão explícita: o curinga '*' do super-admin não seleciona o fluxo
    # de professor — quem tem acesso a tudo continua designando qualquer
    # docente da unidade.
    if not current_user.has_explicit_permission('reservation:create_pending'):
        return teachers
    permitidos = {current_user.id}
    if reservation is not None and reservation.teacher_id:
        permitidos.add(reservation.teacher_id)
    filtrados = [t for t in teachers if t.id in permitidos]
    if current_user.id not in {t.id for t in filtrados}:
        # Conta com fluxo de professor fora do escopo da listagem: o próprio
        # criador segue disponível para registrar a reserva.
        filtrados.append(current_user)
    return filtrados

def _load_range_occupancy(classroom_id, teacher_id, start_date, end_date,
                          unity_id, start_time, end_time):
    """Pré-carrega a ocupação de um intervalo em 3 consultas (sala, docente,
    feriados) — substitui as 3 queries por dia da tela de repetição.

    Como o horário é fixo para todos os dias do lote, a sobreposição de janela
    é aplicada direto no SQL. Retorna:
        (sala_ocupada: set[date], docente_ocupado: set[date],
         feriados: dict[date, nome])
    """
    room_dates = {r.date for r in Reservation.query.filter(
        Reservation.classroom_id == classroom_id,
        Reservation.date >= start_date, Reservation.date <= end_date,
        Reservation.status == 'approved',
        Reservation.start_time < end_time,
        Reservation.end_time > start_time,
    ).all()}

    teacher_dates = set()
    if teacher_id:
        teacher_dates = {r.date for r in Reservation.query.filter(
            Reservation.teacher_id == teacher_id,
            Reservation.date >= start_date, Reservation.date <= end_date,
            Reservation.status.in_(['approved', 'pending']),
            Reservation.start_time < end_time,
            Reservation.end_time > start_time,
        ).all()}

    holidays = {h.date: h.name for h in Holiday.query.filter(
        Holiday.date >= start_date, Holiday.date <= end_date,
        Holiday.is_active == True,
        Holiday.unity_id == unity_id,
    ).all()}

    return room_dates, teacher_dates, holidays

def _courses_for_current_unity():
    return Course.query.filter_by(unity_id=current_unity_id(), is_active=True).order_by(Course.name).all()

def _subjects_for_current_unity():
    return Subject.query.filter_by(unity_id=current_unity_id(), is_active=True).order_by(Subject.name).all()

def _subject_choices():
    """Opções do campo Disciplina: todas as disciplinas ativas da unidade,
    independentemente do curso selecionado."""
    subjects = _subjects_for_current_unity()
    return [(0, '-- Nenhum --')] + [(s.id, f"{s.name}") for s in subjects]

def _titulo_reserva(form):
    """Título final da reserva: o assunto quando preenchido; senão o nome do
    curso (obrigatório) e, por segurança, um rótulo genérico. O modelo exige
    título não nulo e ele aparece como destaque nas listas e no compartilhar."""
    return ((form.title.data or '').strip()
            or dict(form.course.choices).get(form.course.data)
            or 'Reserva de sala')

def _classrooms_for_current_unity():
    return Classroom.query.filter_by(unity_id=current_unity_id(), is_active=True).order_by(Classroom.code).all()

def _grupos_notificacao_unidade():
    return NotificationGroup.query.filter_by(
        unity_id=current_unity_id()).order_by(NotificationGroup.name).all()

def _preparar_campos_notificacao(form):
    """Choices dos destinatários da seção Notificações do formulário: grupos
    personalizados da unidade ativa e usuários ativos do escopo dela."""
    form.notify_groups.choices = [(g.id, g.name) for g in _grupos_notificacao_unidade()]
    form.notify_users.choices = [(u.id, u.full_name) for u in User.query.filter(
        User.is_active_user == True,  # noqa: E712 — comparação de coluna
        User.escopo_unidade(current_unity_id()),
    ).order_by(User.full_name).all()]

def _aplicar_config_notificacao(reservation, form):
    """Grava a configuração de notificações da reserva conforme a seção do
    formulário. Interruptor desligado remove a configuração existente; ligado,
    cria/atualiza com os marcos e destinatários escolhidos (grupos limitados
    aos da unidade da reserva; usuários, apenas contas ativas)."""
    if not form.notify_enabled.data:
        if reservation.notification_config is not None:
            db.session.delete(reservation.notification_config)
        return
    config = reservation.notification_config
    if config is None:
        config = ReservationNotificationConfig(reservation=reservation)
        db.session.add(config)
    config.notify_7d = form.notify_7d.data
    config.notify_24h = form.notify_24h.data
    config.notify_1h = form.notify_1h.data
    config.notify_dia = form.notify_dia.data
    config.notify_criador = form.notify_criador.data
    config.groups = NotificationGroup.query.filter(
        NotificationGroup.id.in_(form.notify_groups.data or [0]),
        NotificationGroup.unity_id == reservation.unity_id).all()
    config.users = User.query.filter(
        User.id.in_(form.notify_users.data or [0]),
        User.is_active_user == True).all()  # noqa: E712 — comparação de coluna

def _get_reservation_scoped(reservation_id):
    """Carrega a reserva da unidade ativa — reservas de outras unidades dão 404."""
    reservation = db.get_or_404(Reservation, reservation_id)
    if reservation.unity_id != current_unity_id():
        abort(404)
    return reservation


def _id_opcional(valor):
    """Id opcional de SelectField dos formulários de reserva: 0 (placeholder
    '-- Nenhum --') e None (campo omitido no POST — requisição malformada,
    cliente antigo) viram None para o banco. A comparação crua `> 0` estourava
    TypeError com None (500) — os campos são Optional() na validação."""
    return valor or None

# Helper functions check_conflict, check_teacher_conflict,
# check_schedule_restrictions e slot_locks foram movidas para
# app/services/scheduling.py — ponto único de validação e gravação atômica
# (proteção contra condição de corrida) e re-exportados acima.

@bp.route('/')
@login_required
def index():
    """Compatibilidade: a raiz de /reservations levava à central do módulo;
    com as seções virando hubs (modelo do Observatório), o caminho da
    Central de reservas agora é /salas-e-reservas — os cards de Reservas
    moram lá."""
    return redirect(url_for('main.hub_salas_reservas'))


# AJAX endpoint to check for holiday/sunday warnings before form submission
@bp.route('/check_holiday', methods=['GET'])
@login_required
def check_holiday():
    """Endpoint JSON do formulário: avisa se a data escolhida cai em
    feriado ativo da unidade (o dia útil seguinte é sugerido)."""
    date_str = request.args.get('date')
    if not date_str:
        return jsonify({'has_warning': False})

    try:
        check_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'has_warning': False})

    holiday = Holiday.query.filter_by(date=check_date, is_active=True, unity_id=current_unity_id()).first()
    if holiday:
        return jsonify({
            'has_warning': True,
            'message': f'Aviso: Esta data é um feriado ({holiday.name}). Reservas estão bloqueadas.'
        })

    if check_date.weekday() == 6:
        return jsonify({
            'has_warning': True,
            'message': 'Aviso: Reservas não podem ser agendadas aos domingos.'
        })

    return jsonify({'has_warning': False})

# Route to create a new reservation
@bp.route('/create', methods=['GET', 'POST'])
@login_required
@require_permission('reservation:create')
def create():
    """Criação de reserva na unidade ativa: nasce Aprovada, Pendente (conflito
    de professor, excesso diário ou criador do fluxo de aprovação) e agenda as
    notificações por reserva escolhidas no formulário."""
    form = ReservationForm()

    classrooms = _classrooms_for_current_unity()
    form.classroom.choices = [(c.id, f"{c.name} ({c.code}) - Cap {c.capacity}") for c in classrooms]
    form.course.choices = [(0, '-- Nenhum --')] + [(c.id, c.name) for c in _courses_for_current_unity()]
    form.subject.choices = _subject_choices()

    teachers = _teachers_para_formulario()
    form.teacher.choices = [(0, '-- Selecionar Professor --')] + [(t.id, f"{t.full_name} ({t.department or t.sector or 'N/A'})") for t in teachers]

    _preparar_campos_notificacao(form)

    preselect = request.args.get('classroom_id', type=int)
    if request.method == 'GET' and preselect:
        form.classroom.data = preselect

    # Atalho da página de Disponibilidade da sala: o + do dia chega com a
    # data na query (ISO). Valor inválido é ignorado — o campo segue vazio.
    preselect_data = request.args.get('date')
    if request.method == 'GET' and preselect_data:
        try:
            form.date.data = date.fromisoformat(preselect_data)
        except ValueError:
            pass

    # Fluxo de professor: o criador já entra designado a si mesmo
    if request.method == 'GET' and current_user.has_explicit_permission('reservation:create_pending'):
        form.teacher.data = current_user.id

    if form.validate_on_submit():
        # Fluxo de professor (POST): a designação é sempre o próprio criador —
        # rejeita a opção vazia (0) e o envio forjado apontando para terceiros.
        if (current_user.has_explicit_permission('reservation:create_pending')
                and form.teacher.data != current_user.id):
            flash('No fluxo de professor, a reserva nasce designada a você: '
                  'selecione o próprio nome no campo Professor.', 'danger')
            return render_template('reservations/create.html', form=form, classrooms=classrooms)

        if form.date.data < date.today():
            flash('Não é possível reservar uma data no passado.', 'danger')
            return render_template('reservations/create.html', form=form, classrooms=classrooms)

        classroom_id = form.classroom.data
        # Multi-unidade: a sala precisa pertencer à unidade ativa
        classroom = db.session.get(Classroom, classroom_id)
        if not classroom or classroom.unity_id != current_unity_id():
            flash('Sala inválida para a unidade ativa.', 'danger')
            return render_template('reservations/create.html', form=form, classrooms=classrooms)

        # Gravação atômica: checagens e INSERT na mesma seção crítica por
        # (sala, data) E (docente, data) — duas requisições simultâneas nunca
        # gravam a mesma janela nem dobram o docente (a segunda reexecuta as
        # checagens após o commit da primeira). Ordem única: sala, depois
        # docente.
        teacher_id = _id_opcional(form.teacher.data)
        stack = ExitStack()

        def _abortar(mensagem):
            """Aborto da seção crítica: solta TUDO antes de montar a resposta
            (mesmo tratamento do edit). O rollback libera os advisory locks
            transacionais — e, no aborto de conflito, também o FOR UPDATE que
            o check_conflict tomou; o stack.close() libera os RLocks de
            processo — o `return render_template(...)` é avaliado antes do
            finally, então sem o close explícito o formulário era renderizado
            com as (sala, data) e (docente, data) ainda retidas (achados do
            OCR no #243). Nada foi escrito: o rollback só libera. Repetir
            close() no finally é no-op."""
            db.session.rollback()
            flash(mensagem, 'danger')
            stack.close()
            return render_template('reservations/create.html', form=form, classrooms=classrooms)

        try:
            # enter_context dentro do try que fecha o stack: uma aquisição
            # que levante libera as já entradas (RLocks globais do processo).
            stack.enter_context(slot_locks(classroom_id, [form.date.data]))
            stack.enter_context(teacher_locks([(teacher_id, form.date.data)]))
            allowed, restriction_msg = check_schedule_restrictions(
                form.date.data, form.start_time.data, form.end_time.data)
            if not allowed:
                return _abortar(restriction_msg)

            conflict = check_conflict(classroom_id, form.date.data, form.start_time.data, form.end_time.data)
            if conflict:
                return _abortar(f'Conflito de sala com "{conflict.title}" ({conflict.start_time.strftime("%H:%M")} - {conflict.end_time.strftime("%H:%M")})')

            is_teacher_conflict = False
            excede_limite_diario = False
            if teacher_id:
                is_teacher_conflict = check_teacher_conflict(
                    teacher_id, form.date.data, form.start_time.data, form.end_time.data
                ) is not None
                # Regra de carga: o docente já chega ao limite de reservas
                # ativas no dia — nasce PENDENTE para avaliação.
                excede_limite_diario = teacher_exceeds_daily_limit(
                    teacher_id, form.date.data)

            # Fluxo de aprovação de professor: quem tem reservation:create_pending
            # (papel Professor) cria reservas que nascem PENDENTES mesmo sem
            # conflito — aguardam avaliação de quem aprova. Permissão explícita:
            # o curinga '*' do super-admin não seleciona o fluxo.
            criador_pendente = current_user.has_explicit_permission('reservation:create_pending')
            status = 'pending' if (criador_pendente or is_teacher_conflict
                                   or excede_limite_diario) else 'approved'

            reservation = Reservation(
                user_id=current_user.id, classroom_id=classroom_id,
                course_id=_id_opcional(form.course.data),
                subject_id=_id_opcional(form.subject.data),
                teacher_id=teacher_id, title=_titulo_reserva(form),
                description=(form.description.data or '').strip() or None,
                date=form.date.data,
                start_time=form.start_time.data, end_time=form.end_time.data,
                status=status,
                unity_id=classroom.unity_id,
                notify_enabled=form.notify_enabled.data
            )
            db.session.add(reservation)
            # Notificações por reserva: o interruptor vem da própria seção do
            # formulário (padrão desativado). Reserva Pendente (conflito de
            # professor) guarda a configuração, mas a varredura só avisa
            # aprovadas — ao aprovar, os avisos começam.
            if form.notify_enabled.data:
                db.session.flush()
                _aplicar_config_notificacao(reservation, form)
            if excede_limite_diario:
                # O aviso referencia a reserva: garante o id antes de criar
                # as notificações (elas saem no mesmo commit).
                db.session.flush()
                notificar_sobrecarga_professor(reservation)
            db.session.commit()
        finally:
            stack.close()

        if is_teacher_conflict:
            flash('Reserva criada como PENDENTE devido a conflito de professor.', 'warning')
            return redirect(url_for('reservations.teacher_conflict_warning', reservation_id=reservation.id))

        if excede_limite_diario:
            professor = db.session.get(User, teacher_id)
            flash(f'Reserva criada como PENDENTE: {professor.full_name} passa de '
                  f'{TEACHER_DAILY_RESERVATION_LIMIT} reservas em '
                  f'{form.date.data.strftime("%d/%m/%Y")}. Os grupos personalizados '
                  f'da unidade foram notificados.', 'warning')
        elif criador_pendente:
            flash('Reserva criada como PENDENTE: aguardando aprovação.', 'warning')
        else:
            flash('Reserva agendada com sucesso!', 'success')
        # Direciona aos detalhes da reserva recém-criada (não à listagem).
        return redirect(url_for('reservations.detail',
                                reservation_id=reservation.id))

    return render_template('reservations/create.html', form=form, classrooms=classrooms)

# Route to view user's own reservations
@bp.route('/my')
@login_required
@require_permission('reservation:read_own')
def my_reservations():
    """Reservas do usuário em duas abas — Atuais/Futuras (hoje em diante) e
    Passadas — cada uma com paginação própria: o período entra no filtro
    antes do paginate."""
    # Aba de período (padrão: atuais e futuras)
    periodo = request.args.get('periodo', 'atuais')
    if periodo not in ('atuais', 'passadas'):
        periodo = 'atuais'
    status = request.args.get('status', 'all')
    # Ordenação escolhida na página (padrão: mais recentes primeiro)
    ordem = request.args.get('ordem', 'data_desc')
    if ordem not in ('data_desc', 'data_asc', 'sala', 'titulo'):
        ordem = 'data_desc'
    # Minhas reservas: as criadas pelo usuário E as em que ele é o professor
    # designado (criadas por terceiros) — o OR já evita duplicidade quando o
    # usuário é criador e professor da mesma reserva.
    query = Reservation.query.filter(
        db.or_(Reservation.user_id == current_user.id,
               Reservation.teacher_id == current_user.id))
    if status != 'all':
        query = query.filter_by(status=status)
    if periodo == 'passadas':
        query = query.filter(Reservation.date < date.today())
    else:
        query = query.filter(Reservation.date >= date.today())
    query = query.join(Classroom, Reservation.classroom_id == Classroom.id)
    if ordem == 'data_asc':
        query = query.order_by(Reservation.date, Reservation.start_time)
    elif ordem == 'sala':
        query = query.order_by(Classroom.name, Reservation.date,
                               Reservation.start_time)
    elif ordem == 'titulo':
        query = query.order_by(Reservation.title, Reservation.date,
                               Reservation.start_time)
    else:
        query = query.order_by(Reservation.date.desc(), Reservation.start_time)

    pagination = query \
        .paginate(page=request.args.get('page', 1, type=int),
                  per_page=RESERVATIONS_PER_PAGE, error_out=False)

    return render_template('reservations/my_reservations.html', pagination=pagination,
                           reservas=pagination.items, periodo=periodo,
                           current_status=status, ordem=ordem)

# Admin route to view all reservations
# Períodos do dia com os mesmos limites do filtro do calendário (schedule.events)
_PERIODOS_RESERVA = {
    'morning': (time(0, 0), time(12, 0)),
    'afternoon': (time(12, 0), time(18, 0)),
    'night': (time(18, 0), time(23, 59)),
}

ORDENS_RESERVA = ('data_asc', 'data_desc', 'sala', 'professor')


def _data_iso(texto):
    """Converte 'AAAA-MM-DD' em date; inválido/vazio vira None (sem filtro)."""
    if not texto:
        return None
    try:
        return datetime.strptime(texto, '%Y-%m-%d').date()
    except ValueError:
        return None


@bp.route('/all')
@login_required
@require_permission('reservation:read_all')
def all_reservations():
    """Lista gerencial das reservas da unidade, em duas abas — Atuais/Futuras
    (hoje em diante) e Passadas — com os mesmos filtros do calendário (datas,
    período do dia, sala, professor, curso, disciplina) mais status e
    ordenação. Padrão: data crescente, da atual para a futura."""
    periodo = request.args.get('periodo', 'atuais')
    if periodo not in ('atuais', 'passadas'):
        periodo = 'atuais'
    ordem = request.args.get('ordem', 'data_asc')
    if ordem not in ORDENS_RESERVA:
        ordem = 'data_asc'

    hoje = date.today()
    query = Reservation.query.filter_by(unity_id=current_unity_id())
    if periodo == 'atuais':
        query = query.filter(Reservation.date >= hoje)
    else:
        query = query.filter(Reservation.date < hoje)

    # Mesmos filtros do calendário
    data_inicial = _data_iso(request.args.get('start'))
    data_final = _data_iso(request.args.get('end'))
    if data_inicial:
        query = query.filter(Reservation.date >= data_inicial)
    if data_final:
        query = query.filter(Reservation.date <= data_final)

    room_id = request.args.get('room_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    course_id = request.args.get('course_id', type=int)
    subject_id = request.args.get('subject_id', type=int)
    if room_id:
        query = query.filter(Reservation.classroom_id == room_id)
    if teacher_id:
        query = query.filter(Reservation.teacher_id == teacher_id)
    if course_id:
        query = query.filter(Reservation.course_id == course_id)
    if subject_id:
        query = query.filter(Reservation.subject_id == subject_id)

    # Status (antiga barra de abas virou filtro comum)
    status = request.args.get('status', '')
    if status in ('approved', 'pending', 'cancelled'):
        query = query.filter(Reservation.status == status)

    # Período do dia: sobreposição de horário, igual ao calendário
    period = request.args.get('period', '')
    if period in _PERIODOS_RESERVA:
        p_start, p_end = _PERIODOS_RESERVA[period]
        query = query.filter(Reservation.start_time < p_end, Reservation.end_time > p_start)

    # Ordenação (padrão: data crescente — da atual para a futura)
    if ordem == 'data_desc':
        query = query.order_by(Reservation.date.desc(), Reservation.start_time.desc())
    elif ordem == 'sala':
        query = query.join(Classroom, Reservation.classroom_id == Classroom.id) \
                     .order_by(Classroom.code, Reservation.date, Reservation.start_time)
    elif ordem == 'professor':
        query = query.join(User, Reservation.teacher_id == User.id) \
                     .order_by(User.full_name, Reservation.date, Reservation.start_time)
    else:
        query = query.order_by(Reservation.date, Reservation.start_time)

    pagination = query.paginate(page=request.args.get('page', 1, type=int),
                                per_page=RESERVATIONS_PER_PAGE, error_out=False)

    uid = current_unity_id()
    # Abas preservam os filtros ativos ao trocar (menos a página e o próprio
    # período, que cada aba define explicitamente)
    base_args = {k: v for k, v in request.args.to_dict().items()
                 if k not in ('page', 'periodo')}

    return render_template('reservations/all.html',
                           pagination=pagination, reservas=pagination.items,
                           periodo=periodo, ordem=ordem, base_args=base_args,
                           # IDs já convertidos pela rota (type=int): o template
                           # reflete o filtro que a rota APLICOU — não a URL crua.
                           filtro_room=room_id, filtro_teacher=teacher_id,
                           filtro_course=course_id, filtro_subject=subject_id,
                           classrooms=Classroom.query.filter_by(unity_id=uid, is_active=True).order_by(Classroom.code).all(),
                           teachers=_teachers_for_current_unity(),
                           courses=Course.query.filter_by(unity_id=uid, is_active=True).order_by(Course.name).all(),
                           subjects=Subject.query.filter_by(unity_id=uid, is_active=True).order_by(Subject.name).all())

# Route to view details of a specific reservation
@bp.route('/<int:reservation_id>')
@login_required
def detail(reservation_id):
    """Detalhe da reserva: leitura global, ou do próprio/dono via
    reservation:read_own — professor designado também lê (ações seguem as
    regras de cada rota)."""
    reservation = _get_reservation_scoped(reservation_id)
    # Permite ver se tem permissão global, OU se tem permissão de ler as
    # próprias e é o dono OU o professor designado da reserva (vínculo dá
    # acesso de leitura; ações continuam nas regras de cada rota).
    if not current_user.has_permission('reservation:read_all'):
        vinculado = (reservation.user_id == current_user.id
                     or reservation.teacher_id == current_user.id)
        if not (current_user.has_permission('reservation:read_own') and vinculado):
            abort(403)
    series_count = _series_count(reservation)
    # Compartilhar é leitura, mas não faz sentido para registro histórico
    # (reserva passada) nem para reserva cancelada.
    can_share = (reservation.status != 'cancelled'
                 and reservation.date >= date.today())
    # Pendente com docente já aprovado sobreposto: quem aprova precisa saber
    # ANTES do clique — o botão Aprovar avisa e pede confirmação (o approve
    # só aceita a sobreposição com a confirmação que esse aviso envia).
    conflito_docente_aprovado = None
    if (reservation.status == 'pending' and reservation.teacher_id
            and current_user.has_permission('reservation:approve')):
        conflito_docente_aprovado = check_teacher_conflict(
            reservation.teacher_id, reservation.date,
            reservation.start_time, reservation.end_time,
            exclude_id=reservation.id, somente_aprovadas=True)
    return render_template('reservations/detail.html', reservation=reservation,
                           series_count=series_count, can_share=can_share,
                           conflito_docente_aprovado=conflito_docente_aprovado,
                           share_texts=build_reservation_share_texts(reservation))

# As notificações são configuradas na própria reserva (seção Notificações do
# formulário de criar/editar: interruptor, antecedências e destinatários). O
# detalhe apenas mostra o estado e aponta para a edição.

# Route to edit a reservation (Admin or Owner)
@bp.route('/<int:reservation_id>/edit', methods=['GET', 'POST'])
@login_required
@require_permission_or_owner('reservation:edit_all')
def edit(reservation_id):
    """Edição de reserva futura (passadas são registro histórico): revalida
    conflitos e mantém o status quando não há motivo de pendência."""
    reservation = _get_reservation_scoped(reservation_id)
    if reservation.date < date.today():
        flash('Reservas passadas não podem ser editadas.', 'warning')
        return redirect(url_for('reservations.detail', reservation_id=reservation.id))

    form = ReservationForm()

    classrooms = _classrooms_for_current_unity()
    form.classroom.choices = [(c.id, f"{c.name} ({c.code}) - Cap {c.capacity}") for c in classrooms]
    form.course.choices = [(0, '-- Nenhum --')] + [(c.id, c.name) for c in _courses_for_current_unity()]
    form.subject.choices = _subject_choices()
    teachers = _teachers_para_formulario(reservation)
    form.teacher.choices = [(0, '-- Selecionar Professor --')] + [(t.id, f"{t.full_name} ({t.department or t.sector or 'N/A'})") for t in teachers]

    _preparar_campos_notificacao(form)

    if request.method == 'GET':
        form.classroom.data = reservation.classroom_id
        form.course.data = reservation.course_id if reservation.course_id else 0
        form.subject.data = reservation.subject_id if reservation.subject_id else 0
        form.teacher.data = reservation.teacher_id if reservation.teacher_id else 0
        form.title.data = reservation.title
        form.description.data = reservation.description
        form.date.data = reservation.date
        form.start_time.data = reservation.start_time
        form.end_time.data = reservation.end_time
        config = reservation.notification_config
        if config is not None:
            form.notify_enabled.data = reservation.notify_enabled
            form.notify_7d.data = config.notify_7d
            form.notify_24h.data = config.notify_24h
            form.notify_1h.data = config.notify_1h
            form.notify_dia.data = config.notify_dia
            form.notify_criador.data = config.notify_criador
            form.notify_groups.data = [g.id for g in config.groups]
            form.notify_users.data = [u.id for u in config.users]

    if form.validate_on_submit():
        # Fluxo de professor: mantém a designação antiga (reservas legadas de
        # terceiros continuam na lista), mas qualquer troca de docente só pode
        # apontar para o próprio criador.
        if current_user.has_explicit_permission('reservation:create_pending'):
            novo_professor = _id_opcional(form.teacher.data)
            if novo_professor != reservation.teacher_id \
                    and novo_professor != current_user.id:
                flash('No fluxo de professor, a designação só pode apontar '
                      'para você mesmo.', 'danger')
                return render_template('reservations/edit.html', form=form, reservation=reservation)

        classroom_id = form.classroom.data
        # Multi-unidade: a sala precisa pertencer à unidade ativa
        classroom = db.session.get(Classroom, classroom_id)
        if not classroom or classroom.unity_id != current_unity_id():
            flash('Sala inválida para a unidade ativa.', 'danger')
            return render_template('reservations/edit.html', form=form, reservation=reservation)

        # Mesma seção crítica da criação (sala, depois docente — o lock de
        # docente é do NOVO docente do formulário, que é o que a revalidação
        # abaixo confere): revalida restrições e conflitos já enxergando o
        # estado consolidado (edit + approve concorrentes).
        teacher_id_novo = _id_opcional(form.teacher.data)
        # Sala ORIGEM entra nas travas junto com a DESTINO (chaves originais
        # capturadas antes de qualquer trava): duas edições que trocam duas
        # reservas aprovadas de sala no mesmo dia formavam ciclo no FOR
        # UPDATE do check_conflict — A segura a linha própria (em X) e pede
        # a de B (em Y); B segura a própria (em Y) e pede a de A (em X).
        # Ordem canônica por sala, datas ordenadas dentro de cada sala
        # (mesma regra da série) — achado CodeRabbit #243.
        chaves_originais = (reservation.classroom_id, reservation.date)
        por_sala = {}
        for sala, data in {(reservation.classroom_id, reservation.date),
                           (classroom_id, form.date.data)}:
            por_sala.setdefault(sala, set()).add(data)
        stack = ExitStack()

        def _abortar(mensagem, categoria):
            """Aborto da seção crítica: solta TUDO antes de montar a resposta.

            O rollback libera o FOR UPDATE e os advisory locks transacionais;
            o stack.close() libera os RLocks de processo — o `return
            render_template(...)` é avaliado ANTES do finally, então sem o
            close explícito as (sala, data) e (docente, data) ficavam
            retidas durante o template inteiro (achados do OCR no #243).
            Nenhum aborto escreveu: o rollback só libera. `mensagem` chega
            montada — depois do rollback os objetos expiram, e reler um
            deles aqui reabriria a janela de "linha sumiu" que o aborto
            acabou de detectar. Repetir close() no finally é no-op."""
            db.session.rollback()
            flash(mensagem, categoria)
            stack.close()
            return render_template('reservations/edit.html',
                                   form=form, reservation=reservation)

        try:
            # enter_context DENTRO do escopo fechado pelo finally (achado
            # OCR #243): se uma aquisição levantar (ex.: falha no advisory
            # lock do PostgreSQL), as já entradas são liberadas pelo
            # close() — fora dele, os RLocks globais do processo ficariam
            # retidos para sempre e as (sala, data) travariam.
            for sala in sorted(por_sala):
                stack.enter_context(slot_locks(sala, sorted(por_sala[sala])))
            stack.enter_context(teacher_locks([(teacher_id_novo, form.date.data)]))
            # Re-leitura COM row lock: o status lido no gate veio antes do
            # lock — um approve concorrente pode ter commitado approved. Sem
            # a re-leitura, o downgrade abaixo veria status pendente obsoleto
            # e a reserva ficaria aprovada sobre o docente/sala novos.
            reservation = db.session.execute(
                select(Reservation).where(Reservation.id == reservation.id)
                .with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if reservation is None:
                # Linha apagada entre o load e o lock: o rollback solta os
                # advisory locks antes da página de erro (o aborto levanta, e
                # o finally fecha o stack).
                db.session.rollback()
                abort(404)
            # Rechecagem de chaves: as chaves originais capturadas antes das
            # travas podem ter mudado (outro edit commitou sala/data antes de
            # nós pegarmos as travas) — as travas de origem teriam sido
            # tomadas sobre valores velhos. Aborta para retry.
            if (reservation.classroom_id, reservation.date) != chaves_originais:
                return _abortar('A reserva foi editada durante a alteração (sala '
                                'ou data mudaram) — tente de novo.', 'warning')
            # Rechecagem da designação APÓS a re-leitura: um gestor pode ter
            # trocado o docente entre a checagem pré-travas e aqui — o
            # formulário ainda carrega o docente velho, e gravá-lo o
            # restauraria por cima da troca (a regra vale para o docente
            # ATUAL). (CodeRabbit #243)
            if current_user.has_explicit_permission('reservation:create_pending'):
                novo_professor = _id_opcional(form.teacher.data)
                if novo_professor != reservation.teacher_id \
                        and novo_professor != current_user.id:
                    return _abortar('No fluxo de professor, a designação só pode '
                                    'apontar para você mesmo.', 'danger')
            allowed, restriction_msg = check_schedule_restrictions(
                form.date.data, form.start_time.data, form.end_time.data)
            if not allowed:
                return _abortar(restriction_msg, 'danger')

            conflict = check_conflict(classroom_id, form.date.data, form.start_time.data,
                                      form.end_time.data, exclude_id=reservation.id)
            if conflict:
                # A mensagem é montada AQUI, sob lock e antes do rollback —
                # depois dele a reserva conflitante expira.
                return _abortar(f'Conflito de sala com "{conflict.title}"', 'danger')

            # Valores-alvo calculados antes de atribuir: a comparação diz se
            # a edição muda algum dado da reserva — reenviar o formulário
            # sem alterações não pode custar a aprovação ao professor.
            novos_dados = {
                'classroom_id': classroom_id,
                'unity_id': classroom.unity_id,
                'course_id': _id_opcional(form.course.data),
                'subject_id': _id_opcional(form.subject.data),
                'teacher_id': _id_opcional(form.teacher.data),
                'title': _titulo_reserva(form),
                'description': (form.description.data or '').strip() or None,
                'date': form.date.data,
                'start_time': form.start_time.data,
                'end_time': form.end_time.data,
            }
            atuais = {campo: getattr(reservation, campo) for campo in novos_dados}
            # Descrição legada pode guardar '': vazio e None são a mesma
            # ausência de descrição na comparação.
            atuais['description'] = (reservation.description or '').strip() or None
            dados_alterados = any(atuais[campo] != valor
                                  for campo, valor in novos_dados.items())
            for campo, valor in novos_dados.items():
                setattr(reservation, campo, valor)
            # Notificações por reserva: interruptor, marcos e destinatários
            # da seção do formulário (desligado remove a configuração).
            reservation.notify_enabled = form.notify_enabled.data
            _aplicar_config_notificacao(reservation, form)

            # Recheck de docente na edição (a criação já fazia; a edição não):
            # mudar data/horário/professor pode criar sobreposição — a reserva
            # volta a PENDENTE, mesmo critério da criação. A carga diária do
            # docente também revalida, excluindo a própria reserva da contagem.
            teacher_conflict = False
            excede_limite_diario = False
            if reservation.teacher_id:
                teacher_conflict = check_teacher_conflict(
                    reservation.teacher_id, reservation.date, reservation.start_time,
                    reservation.end_time, exclude_id=reservation.id) is not None
                excede_limite_diario = teacher_exceeds_daily_limit(
                    reservation.teacher_id, reservation.date,
                    exclude_id=reservation.id)
            # Fluxo de professor (mesma regra da criação): quem tem
            # reservation:create_pending não carrega a aprovação anterior ao
            # editar — dados novos voltam à avaliação; sem mudança de dados,
            # a aprovação permanece.
            criador_pendente = current_user.has_explicit_permission('reservation:create_pending')
            downgrade_warranted = ((criador_pendente and dados_alterados)
                                   or teacher_conflict or excede_limite_diario)
            if downgrade_warranted and reservation.status == 'approved':
                reservation.status = 'pending'
            if excede_limite_diario:
                notificar_sobrecarga_professor(reservation)

            # Downgrade condicional DENTRO da transação da edição — o par
            # commit→sweep deixava janela de crash entre os dois commits com
            # a reserva aprovada e conflitante. No SQLite pega também o flip
            # do approve ocorrido após a re-leitura (chaves diferentes não se
            # excluem lá — o CAS do approve só casa com as chaves DELE); no
            # PostgreSQL é no-op (o row lock já serializou — ou o próprio
            # flush rebaixou, e o UPDATE casa 0 linhas).
            if downgrade_warranted:
                db.session.execute(
                    update(Reservation)
                    .where(Reservation.id == reservation.id,
                           Reservation.status == 'approved')
                    .values(status='pending'))
            db.session.commit()
            if downgrade_warranted:
                try:
                    db.session.refresh(reservation)  # flashes refletem o final
                except InvalidRequestError:
                    # Linha APAGADA no instante pós-commit (CodeRabbit #243):
                    # o refresh sem linha levanta InvalidRequestError em 2.0.54
                    # (ObjectDeletedError é subclasse e NÃO é o que sai daqui).
                    # A instância expirou — não ler atributos dela (status,
                    # data e id releriam a linha apagada): responde flash +
                    # redirect pela LISTA, usando o id da rota.
                    flash('O downgrade foi aplicado, mas a reserva foi removida '
                          'em seguida por outra operação.', 'warning')
                    return redirect(url_for('reservations.my_reservations'))
        finally:
            stack.close()

        if teacher_conflict and reservation.status == 'pending':
            flash('Reserva atualizada como PENDENTE devido a conflito de professor.', 'warning')
        elif excede_limite_diario and reservation.status == 'pending':
            flash(f'Reserva atualizada como PENDENTE: o professor passa de '
                  f'{TEACHER_DAILY_RESERVATION_LIMIT} reservas em '
                  f'{reservation.date.strftime("%d/%m/%Y")}. Os grupos '
                  f'personalizados da unidade foram notificados.', 'warning')
        elif criador_pendente and reservation.status == 'pending':
            flash('Reserva atualizada como PENDENTE: aguardando nova aprovação.', 'warning')
        else:
            flash('Reserva atualizada com sucesso.', 'success')
        return redirect(url_for('reservations.detail', reservation_id=reservation.id))

    return render_template('reservations/edit.html', form=form, reservation=reservation)

# Route to cancel a reservation
@bp.route('/<int:reservation_id>/cancel', methods=['POST'])
@login_required
@require_permission_or_owner('reservation:cancel_all')
def cancel(reservation_id):
    """Cancelamento (próprio ou de todas, conforme a permissão): reserva
    passada é histórica e não se cancela; o criador é avisado."""
    reservation = _get_reservation_scoped(reservation_id)
    if reservation.status == 'cancelled':
        flash('Esta reserva já está cancelada.', 'warning')
        return redirect(url_for('reservations.detail', reservation_id=reservation.id))
    if reservation.date < date.today():
        # Reserva passada é registro histórico — ninguém altera, nem admin.
        flash('Não é possível cancelar uma reserva passada.', 'warning')
        return redirect(url_for('reservations.detail', reservation_id=reservation.id))

    status_anterior = reservation.status
    reservation.status = 'cancelled'
    # O criador fica sabendo do cancelamento (a menos que tenha sido ele mesmo).
    notificar_mudanca_status(reservation, status_anterior, ator_id=current_user.id)
    db.session.commit()
    flash('Reserva cancelada.', 'info')
    if current_user.has_permission('reservation:read_all'):
        return redirect(url_for('reservations.all_reservations'))
    return redirect(url_for('reservations.my_reservations'))

# Route to permanently delete a reservation (Admin only)
@bp.route('/<int:reservation_id>/delete', methods=['POST'])
@login_required
@require_permission('reservation:delete_all')
def delete(reservation_id):
    """Exclusão permanente (admin): reservas passadas aprovadas ficam como
    registro do sistema; o criador é avisado da exclusão."""
    reservation = _get_reservation_scoped(reservation_id)
    if reservation.status == 'approved' and reservation.date < date.today():
        # Reserva passada é registro do sistema: fica fora da exclusão.
        flash('Reservas passadas servem como registro e não podem ser excluídas.', 'warning')
        return redirect(url_for('reservations.detail', reservation_id=reservation.id))
    # O criador fica sabendo da exclusão (a menos que tenha sido ele mesmo).
    # O aviso não referencia a reserva: a FK apagaria em cascata junto.
    notificar_exclusao(reservation, ator_id=current_user.id)
    db.session.delete(reservation)
    db.session.commit()
    flash('Reserva excluída permanentemente.', 'info')
    return redirect(url_for('reservations.all_reservations'))

# Route to approve a pending reservation (requires reservation:approve)
@bp.route('/<int:reservation_id>/approve', methods=['POST'])
@login_required
@require_permission('reservation:approve')
def approve(reservation_id):
    """Aprova uma reserva pendente dentro do escopo de acesso do usuário.

    Com reservation:read_all, aprova qualquer pendência da unidade ativa;
    sem ela, exige reservation:read_own e vínculo com a reserva (criador ou
    professor designado) — POST direto em pendência de terceiros recebe 403.
    A aprovação revalida o conflito de sala na seção crítica: se outra
    reserva aprovada surgiu na mesma janela, a pendência permanece.
    """
    reservation = _get_reservation_scoped(reservation_id)
    # A ação segue o mesmo escopo de acesso do detalhe: sem leitura global,
    # só aprova quem tem vínculo com a reserva (criador ou professor
    # designado) — senão o POST direto aprovaria pendência de terceiros.
    if not current_user.has_permission('reservation:read_all'):
        vinculado = (reservation.user_id == current_user.id
                     or reservation.teacher_id == current_user.id)
        if not (current_user.has_permission('reservation:read_own') and vinculado):
            abort(403)
    # Sobreposição de docente confirmada manualmente neste approve (None =
    # aprovação sem sobreposição — ou sem docente).
    sobreposicao_docente_confirmada = None
    if reservation.status == 'pending':
        # As chaves de lock vêm do LOAD da reserva (antes do lock) — uma
        # edição concorrente pode ter trocado docente/sala/data entre o load
        # e o lock, e aprovar com chave velha aprovaria sobreposição que a
        # checagem do docente/sala novos nunca viu. Dentro da seção crítica a
        # linha é RELIDA: se os campos de conflito mudaram, as chaves
        # travadas não são mais as da reserva — aborta para retry (o
        # PostgreSQL, em READ COMMITTED, vê o commit mais recente; no SQLite
        # a própria escrita da edição serializa sob o reader aberto).
        sala_no_lock = reservation.classroom_id
        docente_no_lock = reservation.teacher_id
        data_no_lock = reservation.date

        def _abortar(mensagem, categoria='warning'):
            """Aborto da seção crítica: o rollback solta o FOR UPDATE da
            re-leitura e os advisory locks transacionais ANTES de responder
            (achado do OCR no #243) — até o teardown eles ficavam retidos,
            bloqueando edits/aproves concorrentes nas mesmas chaves. Nenhum
            aborto escreveu: o rollback só libera. `mensagem` chega montada
            (os objetos expiram no rollback) e o redirect usa o id da rota,
            não o de um objeto que pode ter sido apagado."""
            db.session.rollback()
            flash(mensagem, categoria)
            return redirect(url_for('reservations.detail',
                                    reservation_id=reservation_id))

        # Aprovar revalida o conflito de sala dentro da seção crítica:
        # enquanto a reserva estava pendente outra pode ter sido aprovada
        # sobre a mesma janela (ou estar sendo aprovada em paralelo).
        with slot_locks(sala_no_lock, [data_no_lock]), \
                teacher_locks([(docente_no_lock, data_no_lock)]):
            # Re-leitura COM row lock (populate_existing força o refresh do
            # identity map): serializa edit↔approve na própria linha — um
            # refresh puro é leitura simples e deixaria um edit com chaves
            # diferentes commitar ENTRE a re-leitura e o flip (o approve
            # grava só status/reviewed_by; o docente novo ficaria aprovado
            # sem a checagem dele). SQLite ignora o FOR UPDATE — a escrita
            # da edição já serializa no nível do arquivo.
            reservation = db.session.execute(
                select(Reservation).where(Reservation.id == reservation.id)
                .with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if reservation is None:
                # Excluída permanentemente entre o load e o lock: o rollback
                # solta os advisory locks antes da página de erro.
                db.session.rollback()
                abort(404)
            # O gate de pendência roda antes do lock: um cancelamento pode
            # ter commitado nesse intervalo — sem a rechecagem, uma reserva
            # cancelada voltaria a approved.
            if reservation.status != 'pending':
                return _abortar('A reserva mudou de situação durante a aprovação.')
            if (reservation.classroom_id, reservation.teacher_id,
                    reservation.date) != (sala_no_lock, docente_no_lock,
                                          data_no_lock):
                return _abortar('A reserva foi editada durante a aprovação '
                                '(docente, sala ou data mudaram) — tente de novo.')
            conflict = check_conflict(
                reservation.classroom_id, reservation.date,
                reservation.start_time, reservation.end_time,
                exclude_id=reservation.id)
            if conflict:
                return _abortar(
                    f'Não é possível aprovar: a sala já possui a reserva aprovada '
                    f'"{conflict.title}" ({conflict.start_time.strftime("%H:%M")} - '
                    f'{conflict.end_time.strftime("%H:%M")}) nesta janela. '
                    f'A reserva permanece PENDENTE.', 'danger')
            # Revalidação docente (mesma razão da de sala): enquanto a reserva
            # estava pendente, outra do mesmo docente pode ter sido APROVADA
            # sobreposta (outra sala — o slot lock não cruzava). Somente
            # aprovadas: duas pendências sobrepostas do docente se bloqueariam
            # para sempre se contassem pendentes.
            #
            # Sobreposição de DOCENTE é decisão do gestor — é por isso que a
            # reserva nasce PENDENTE "para avaliação do administrador" (seção
            # 6.2 do manual): o approve exige a confirmação explícita enviada
            # pelo botão Aprovar (confirm() no detalhe) e, com ela, aprova.
            # Sem a confirmação a pendência permanece — POST direto não aprova
            # sobreposição sem que o gestor a assuma. Já a SALA é inegociável:
            # sobreposta aprovada bloqueia sempre (gate acima).
            conflito_docente = None
            if reservation.teacher_id:
                conflito_docente = check_teacher_conflict(
                    reservation.teacher_id, reservation.date,
                    reservation.start_time, reservation.end_time,
                    exclude_id=reservation.id, somente_aprovadas=True)
            if conflito_docente:
                if request.form.get('confirmar_conflito_docente') != '1':
                    return _abortar(
                        f'Não é possível aprovar sem confirmação: o docente já possui a reserva '
                        f'aprovada "{conflito_docente.title}" '
                        f'({conflito_docente.start_time.strftime("%H:%M")} - '
                        f'{conflito_docente.end_time.strftime("%H:%M")}) sobreposta nesta janela. '
                        f'Para aprovar mesmo assim, confirme no aviso exibido ao clicar em '
                        f'Aprovar Reserva. A reserva permanece PENDENTE.', 'warning')
                sobreposicao_docente_confirmada = conflito_docente
            # Flip atômico (compare-and-set): o UPDATE só toca a linha se
            # status e campos de conflito — INCLUSIVE horários — continuarem
            # EXATAMENTE os valores travados. No PostgreSQL o row lock já
            # impedia a mudança; no SQLite (FOR UPDATE ignorado) é o que
            # fecha a janela entre a re-leitura e o commit — um edit que
            # mude qualquer campo de conflito faz o rowcount virar 0 e a
            # aprovação abortar (horário incluído: sala/docente/data ficam
            # iguais e a checagem de chave sozinha não o pegaria).
            resultado = db.session.execute(
                update(Reservation)
                .where(Reservation.id == reservation.id,
                       Reservation.status == 'pending',
                       Reservation.classroom_id == sala_no_lock,
                       Reservation.teacher_id == docente_no_lock,
                       Reservation.date == data_no_lock,
                       Reservation.start_time == reservation.start_time,
                       Reservation.end_time == reservation.end_time)
                .values(status='approved', reviewed_by=current_user.id))
            if resultado.rowcount != 1:
                return _abortar('A reserva foi editada ou cancelada durante a aprovação '
                                '— tente de novo.')
            # Espelha o CAS no objeto: as notificações abaixo leem o estado.
            reservation.status = 'approved'
            # Auditoria: registra quem aprovou (coluna antes nunca preenchida)
            reservation.reviewed_by = current_user.id
            # O criador fica sabendo da aprovação (a menos que tenha sido ele mesmo).
            notificar_mudanca_status(reservation, 'pending', ator_id=current_user.id)
            db.session.commit()
        if sobreposicao_docente_confirmada is not None:
            flash('Reserva aprovada. A sobreposição de docente com '
                  f'"{sobreposicao_docente_confirmada.title}" foi confirmada manualmente.',
                  'success')
        else:
            flash('Reserva aprovada.', 'success')
    return redirect(url_for('reservations.detail', reservation_id=reservation.id))

# Warning page for pending teacher conflicts
@bp.route('/<int:reservation_id>/pending-teacher-conflict')
@login_required
def teacher_conflict_warning(reservation_id):
    """Página do aviso de Pendência por conflito de professor, acessível ao
    criador e a quem lê todas as reservas."""
    reservation = _get_reservation_scoped(reservation_id)
    if reservation.user_id != current_user.id and not current_user.has_permission('reservation:read_all'):
        abort(403)
    return render_template('reservations/pending_conflict.html', reservation=reservation)

# ================= REPEAT RESERVATION FEATURE =================

@bp.route('/<int:reservation_id>/repeat', methods=['GET', 'POST'])
@login_required
@require_permission('reservation:create')
def repeat_view(reservation_id):
    """Formulário de repetição semanal da reserva (dono ou edição global):
    a série começa, no mínimo, no dia seguinte ao de hoje."""
    res = _get_reservation_scoped(reservation_id)
    if res.user_id != current_user.id and not current_user.has_permission('reservation:edit_all'):
        abort(403)

    start_date = max(res.date + timedelta(days=1), date.today() + timedelta(days=1))
    original_weekday = res.date.weekday()

    dias_semana_extenso = ['Segunda-feira', 'Terça-feira', 'Quarta-feira', 'Quinta-feira', 'Sexta-feira', 'Sábado', 'Domingo']
    dias_semana_curto = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom']
    meses_curto = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']
    
    res_weekday_str = dias_semana_extenso[original_weekday]

    end_date_str = request.form.get('end_date') or request.args.get('end_date')
    same_day = request.form.get('same_day') == 'true' or request.args.get('same_day') == 'true'
    skip_weekend = request.form.get('skip_weekend') == 'true' or request.args.get('skip_weekend') == 'true'

    if end_date_str:
        try:
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        except ValueError:
            flash('Data final inválida.', 'danger')
            return redirect(url_for('reservations.repeat_view', reservation_id=res.id))

        if end_date < start_date:
            flash('A data final deve ser após a data inicial.', 'danger')
            return redirect(url_for('reservations.repeat_view', reservation_id=res.id))

        if (end_date - start_date).days + 1 > MAX_REPEAT_RANGE_DAYS:
            flash(f'O intervalo da repetição é limitado a {MAX_REPEAT_RANGE_DAYS} dias. '
                  'Crie repetições menores dentro desse limite.', 'warning')
            return redirect(url_for('reservations.repeat_view', reservation_id=res.id))

        # Ocupação do intervalo pré-carregada em 3 consultas (sala, docente e
        # feriados) — em vez de 3 queries por dia do intervalo.
        room_dates, teacher_dates, holiday_names = _load_range_occupancy(
            res.classroom_id, res.teacher_id, start_date, end_date,
            current_unity_id(), res.start_time, res.end_time)

        delta = end_date - start_date
        days = []
        for i in range(delta.days + 1):
            d = start_date + timedelta(days=i)

            if same_day and d.weekday() != original_weekday: continue
            if skip_weekend:
                if d.weekday() == 6: continue
                if d.weekday() == 5 and original_weekday != 5: continue

            # Mesmas regras de check_schedule_restrictions, com os feriados já
            # pré-carregados (o horário é fixo no lote).
            if d.weekday() == 6:
                allowed, msg = False, "Reservas não podem ser agendadas aos domingos."
            elif d in holiday_names:
                allowed, msg = False, f"Reservas não podem ser agendadas em feriados ({holiday_names[d]})."
            elif d.weekday() == 5 and (res.start_time >= time(18, 0) or res.end_time > time(18, 0)):
                allowed, msg = False, "Aos sábados, as reservas são permitidas apenas pela manhã e tarde (até 18:00)."
            else:
                allowed, msg = True, ""

            conflict = d in room_dates
            teacher_conflict = d in teacher_dates

            is_available = allowed and not conflict and not teacher_conflict
            formatted_card_date = f"{dias_semana_curto[d.weekday()]}, {d.day} {meses_curto[d.month - 1]}"
            days.append({
                'date': d, 'formatted_date': formatted_card_date, 'is_available': is_available,
                'message': msg if not allowed else ("Sala Ocupada" if conflict else "Professor Ocupado" if teacher_conflict else "Disponível")
            })

        return render_template('reservations/repeat.html', res=res, start_date=start_date, end_date=end_date, days=days, same_day=same_day, skip_weekend=skip_weekend, res_weekday_str=res_weekday_str, series_count=_series_count(res))

    return render_template('reservations/repeat.html', res=res, start_date=start_date, days=None, same_day=None, skip_weekend=None, res_weekday_str=res_weekday_str, series_count=_series_count(res))

@bp.route('/<int:reservation_id>/repeat_schedule', methods=['POST'])
@login_required
@require_permission('reservation:create')
def repeat_schedule(reservation_id):
    """Gera as repetições semanais a partir da data inicial informada, com
    opções de manter o mesmo dia da semana e pular fins de semana."""
    res = _get_reservation_scoped(reservation_id)
    if res.user_id != current_user.id and not current_user.has_permission('reservation:edit_all'):
        abort(403)

    new_date_str = request.form.get('new_date')
    end_date_str = request.form.get('end_date')
    same_day = request.form.get('same_day') == 'true'
    skip_weekend = request.form.get('skip_weekend') == 'true'
    
    try:
        new_date = datetime.strptime(new_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Data inválida.', 'danger')
        return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    # A tela já limita a max(data da reserva, hoje) + 1; o servidor repete a
    # regra — um POST forjado não pode criar reserva no passado.
    minimo = max(res.date + timedelta(days=1), date.today() + timedelta(days=1))
    if new_date < minimo:
        flash('A repetição precisa ser em data futura (após a reserva e após hoje).', 'danger')
        return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    excede_limite_diario = False

    def _abortar(mensagem):
        """Aborto da repetição dentro das travas: o rollback solta os advisory
        locks transacionais — e, quando o aborto vem de um conflito, também o
        FOR UPDATE que o check_conflict tomou — ANTES de responder; mesmo
        tratamento dos outros escritores (achado do OCR no #243). Nada foi
        escrito: só libera. O redirect usa o id da rota — o objeto expira no
        rollback."""
        db.session.rollback()
        flash(mensagem, 'danger')
        return redirect(url_for('reservations.repeat_view', reservation_id=reservation_id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    # Sala, depois docente (ordem única): a repetição leva o docente da
    # origem para a nova data — sem o lock, outra gravação em sala diferente
    # para o mesmo docente passaria pela checagem no meio.
    with slot_locks(res.classroom_id, [new_date]), \
            teacher_locks([(res.teacher_id, new_date)]):
        allowed, msg = check_schedule_restrictions(new_date, res.start_time, res.end_time)
        if not allowed:
            return _abortar(msg)

        conflict = check_conflict(res.classroom_id, new_date, res.start_time, res.end_time)
        if conflict:
            return _abortar(f'Conflito de sala em {new_date}.')

        # Conflito de docente — mesma regra do lote de repetição, que recusa
        # a data: a janela já ocupada para o docente em OUTRA sala não pode
        # nascer aprovada aqui (o lote checa desde a #233; a repetição única
        # só tinha sala e limite diário).
        if res.teacher_id and check_teacher_conflict(
                res.teacher_id, new_date, res.start_time, res.end_time) is not None:
            return _abortar(f'Docente já possui reserva sobreposta em '
                            f'{new_date.strftime("%d/%m/%Y")} — repetição não criada.')

        # Série de repetição: origem e geradas compartilham o mesmo grupo.
        # Carga docente: se a repetição leva o professor além do limite
        # diário, nasce PENDENTE (e notifica) em vez de aprovada. Criador com
        # reservation:create_pending (professor): nasce PENDENTE sempre —
        # permissão explícita, sem expandir o curinga '*'.
        criador_pendente = current_user.has_explicit_permission('reservation:create_pending')
        if res.repeat_group_id is None:
            res.repeat_group_id = res.id
        excede_limite_diario = res.teacher_id is not None and teacher_exceeds_daily_limit(
            res.teacher_id, new_date)
        new_res = Reservation(
            user_id=current_user.id, classroom_id=res.classroom_id, course_id=res.course_id,
            subject_id=res.subject_id, teacher_id=res.teacher_id, title=res.title,
            description=res.description, date=new_date, start_time=res.start_time,
            end_time=res.end_time,
            status='pending' if (criador_pendente or excede_limite_diario) else 'approved',
            unity_id=res.unity_id,
            repeat_group_id=res.repeat_group_id
        )
        db.session.add(new_res)
        if excede_limite_diario:
            # O aviso referencia a reserva: garante o id antes de notificar.
            db.session.flush()
            notificar_sobrecarga_professor(new_res)
        db.session.commit()
    if excede_limite_diario:
        flash(f'Reserva agendada como PENDENTE para {new_date}: o professor passa de '
              f'{TEACHER_DAILY_RESERVATION_LIMIT} reservas no dia. Os grupos '
              f'personalizados da unidade foram notificados.', 'warning')
    elif criador_pendente:
        flash(f'Reserva agendada como PENDENTE para {new_date}: '
              'aguardando aprovação.', 'warning')
    else:
        flash(f'Reserva agendada com sucesso para {new_date}.', 'success')
    return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

@bp.route('/<int:reservation_id>/repeat_schedule_all', methods=['POST'])
@login_required
@require_permission('reservation:create')
def repeat_schedule_all(reservation_id):
    """Variante que preenche o intervalo inteiro entre data inicial e final
    (mesmas opções de dia fixo e fins de semana)."""
    res = _get_reservation_scoped(reservation_id)
    if res.user_id != current_user.id and not current_user.has_permission('reservation:edit_all'):
        abort(403)

    start_date_str = request.form.get('start_date')
    end_date_str = request.form.get('end_date')
    same_day = request.form.get('same_day') == 'true'
    skip_weekend = request.form.get('skip_weekend') == 'true'
    
    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Datas inválidas.', 'danger')
        return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    # Mesma janela mínima da tela (max(data da reserva, hoje) + 1) e fim não
    # pode anteceder o início — POST forjado não cria reservas no passado.
    minimo = max(res.date + timedelta(days=1), date.today() + timedelta(days=1))
    if start_date < minimo or end_date < start_date:
        flash('Intervalo de datas inválido: a repetição começa após a reserva '
              'e após hoje, e o fim não antecede o início.', 'danger')
        return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    if (end_date - start_date).days + 1 > MAX_REPEAT_RANGE_DAYS:
        flash(f'O intervalo da repetição é limitado a {MAX_REPEAT_RANGE_DAYS} dias. '
              'Crie repetições menores dentro desse limite.', 'warning')
        return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

    scheduled_count = 0
    pendentes_count = 0
    current_date = start_date
    original_weekday = res.date.weekday()

    # Seção crítica de todo o intervalo: as checagens das N datas enxergam o
    # estado consolidado e nenhuma reserva concorrente grava no meio do lote.
    range_dates = []
    d = start_date
    while d <= end_date:
        range_dates.append(d)
        d += timedelta(days=1)

    # Criador com reservation:create_pending (papel Professor): todas as
    # reservas do lote nascem PENDENTES, independente de carga docente —
    # permissão explícita, sem expandir o curinga '*'.
    criador_pendente = current_user.has_explicit_permission('reservation:create_pending')

    # Lote: sala E docente travados no intervalo inteiro (mesma expansão de
    # chaves do lado da sala — a revalidação docente por data do momento da
    # gravação fica race-free dentro do lock).
    with slot_locks(res.classroom_id, range_dates), \
            teacher_locks([(res.teacher_id, d) for d in range_dates]):
        # Sala e feriados pré-carregados em 2 consultas — em vez de 2 queries
        # por dia do intervalo. O horário é fixo no lote, então a sobreposição
        # de janela entra direto no SQL (mesmo caminho do GET da tela
        # Repetir). A sala é protegida pelo slot lock do intervalo: nenhuma
        # reserva concorrente grava nessas (sala, data) sem o mesmo lock, e
        # feriados não concorrem com gravação de reservas.
        room_dates, _, holiday_names = _load_range_occupancy(
            res.classroom_id, None, start_date, end_date,
            current_unity_id(), res.start_time, res.end_time)

        while current_date <= end_date:
            if same_day and current_date.weekday() != original_weekday:
                current_date += timedelta(days=1)
                continue
            if skip_weekend:
                if current_date.weekday() == 6:
                    current_date += timedelta(days=1)
                    continue
                if current_date.weekday() == 5 and original_weekday != 5:
                    current_date += timedelta(days=1)
                    continue

            # Mesmas regras de check_schedule_restrictions (domingo, feriado
            # da unidade e sábado após 18h), com os feriados já pré-carregados
            # — regra ÚNICA, sem cópia local que envelhece (achado OCR #243).
            allowed, _ = check_schedule_restrictions(
                current_date, res.start_time, res.end_time,
                holidays=holiday_names)

            if allowed:
                conflict = current_date in room_dates
                if not conflict:
                    # Docente revalidado por data no momento da gravação (em
                    # vez de snapshot pré-lote): uma reserva concorrente em
                    # OUTRA sala para o mesmo docente não passa por este slot
                    # lock, então a pré-carga do docente ficaria obsoleta até
                    # o fim do lote. Sala e feriados podem ser pré-carregados
                    # porque o lock cobre a dimensão (sala, data).
                    teacher_conflict = False
                    excede = False
                    if res.teacher_id:
                        teacher_conflict = check_teacher_conflict(
                            res.teacher_id, current_date,
                            res.start_time, res.end_time) is not None
                        if not teacher_conflict:
                            excede = teacher_exceeds_daily_limit(
                                res.teacher_id, current_date)
                    if not teacher_conflict:
                        # Série de repetição: origem e geradas no mesmo grupo.
                        # Carga docente: a repetição que leva o professor além
                        # do limite diário nasce PENDENTE (e notifica) em vez
                        # de aprovada — conflito de horário segue pulando o dia.
                        if res.repeat_group_id is None:
                            res.repeat_group_id = res.id
                        new_res = Reservation(
                            user_id=current_user.id, classroom_id=res.classroom_id, course_id=res.course_id,
                            subject_id=res.subject_id, teacher_id=res.teacher_id, title=res.title,
                            description=res.description, date=current_date, start_time=res.start_time,
                            end_time=res.end_time,
                            status='pending' if (criador_pendente or excede) else 'approved',
                            unity_id=res.unity_id,
                            repeat_group_id=res.repeat_group_id
                        )
                        db.session.add(new_res)
                        if excede:
                            # O aviso referencia a reserva: garante o id.
                            db.session.flush()
                            notificar_sobrecarga_professor(new_res)
                            pendentes_count += 1
                        scheduled_count += 1
            current_date += timedelta(days=1)

        db.session.commit()
    if criador_pendente:
        flash(f'{scheduled_count} novas reservas criadas como PENDENTES: '
              'aguardando aprovação.', 'warning')
        if pendentes_count:
            flash(f'Sendo {pendentes_count} delas também por carga docente: o '
                  f'professor passa de {TEACHER_DAILY_RESERVATION_LIMIT} '
                  'reservas no dia. Os grupos personalizados da unidade foram '
                  'notificados.', 'warning')
    else:
        flash(f'{scheduled_count} novas reservas agendadas com sucesso.', 'success')
        if pendentes_count:
            flash(f'{pendentes_count} delas nasceram PENDENTES: o professor passa de '
                  f'{TEACHER_DAILY_RESERVATION_LIMIT} reservas no dia. Os grupos '
                  f'personalizados da unidade foram notificados.', 'warning')
    return redirect(url_for('reservations.repeat_view', reservation_id=res.id, end_date=end_date_str, same_day=same_day, skip_weekend=skip_weekend))

# ================= SERIES MANAGEMENT (agendamentos repetidos) =================

def _series_members(res):
    """Reservas da série de repetição (origem + geradas pela tela Repetir).

    A origem recebe repeat_group_id = próprio id no momento em que a primeira
    repetição é criada; toda reserva gerada carrega o mesmo grupo.
    """
    group_id = res.repeat_group_id or res.id
    members = Reservation.query.filter(
        Reservation.repeat_group_id == group_id
    ).order_by(Reservation.date, Reservation.start_time).all()
    return group_id, members


def _series_count(res):
    """Quantas reservas pertencem à série da reserva (grupo próprio ou dela)."""
    group_id = res.repeat_group_id or res.id
    return db.session.query(Reservation.id).filter(
        Reservation.repeat_group_id == group_id).count()


def _check_series_view_access(res):
    """Ver a série: dono da reserva, professor designado ou quem lê todas.
    O acesso por vínculo exige reservation:read_own, como no detalhe — um
    vinculado com papel sem leitura não abre a página da série."""
    if current_user.has_permission('reservation:read_all'):
        return
    vinculado = (res.user_id == current_user.id
                 or res.teacher_id == current_user.id)
    if not (vinculado and current_user.has_permission('reservation:read_own')):
        abort(403)


@bp.route('/<int:reservation_id>/series')
@login_required
def series_manage(reservation_id):
    """Página da série: próximas (editáveis em lote conforme a permissão) e
    passadas/canceladas — exige menos de duas reservas para nem abrir."""
    res = _get_reservation_scoped(reservation_id)
    _check_series_view_access(res)

    _, members = _series_members(res)
    if len(members) < 2:
        flash('Esta reserva não possui repetições geradas.', 'info')
        return redirect(url_for('reservations.detail', reservation_id=res.id))

    today = date.today()
    upcoming = [m for m in members if m.date >= today and m.status != 'cancelled']
    upcoming_ids = {m.id for m in upcoming}
    finished = [m for m in members if m.id not in upcoming_ids]

    return render_template('reservations/series.html', res=res,
                           upcoming=upcoming, finished=finished,
                           classrooms=_classrooms_for_current_unity(),
                           can_edit=(res.user_id == current_user.id
                                     or current_user.has_permission('reservation:edit_all')),
                           can_cancel=(current_user.has_permission('reservation:cancel_all')
                                       or (current_user.has_permission('reservation:cancel_own')
                                           and res.user_id == current_user.id)),
                           can_delete=current_user.has_permission('reservation:delete_all'))

@bp.route('/<int:reservation_id>/series/edit', methods=['POST'])
@login_required
def series_edit(reservation_id):
    """Edita em lote as reservas futuras selecionadas da série (dono ou
    edição global), revalidando conflitos para cada data."""
    res = _get_reservation_scoped(reservation_id)
    _check_series_view_access(res)
    if res.user_id != current_user.id and not current_user.has_permission('reservation:edit_all'):
        abort(403)

    selected = _selected_series_members(res)
    today = date.today()
    is_admin = current_user.has_permission('reservation:edit_all')
    targets = [m for m in selected
               if m.date >= today and m.status != 'cancelled'
               and (is_admin or m.user_id == current_user.id)]
    if not targets:
        flash('Selecione ao menos uma reserva futura da série para editar.', 'warning')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    def _parse_time(value):
        """time a partir de 'HH:MM'; None quando vazio; erro se inválido."""
        if not value:
            return None
        try:
            return datetime.strptime(value, '%H:%M').time()
        except ValueError:
            raise ValueError('Horário inválido.')

    try:
        new_start = _parse_time(request.form.get('start_time'))
        new_end = _parse_time(request.form.get('end_time'))
    except ValueError:
        flash('Horário inválido.', 'danger')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))
    if new_start and new_end and new_end <= new_start:
        flash('O horário de término deve ser após o início.', 'danger')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    # Campos opcionais: vazio = mantém o valor atual de cada reserva. Mesma
    # validação do ReservationForm — aqui o campo é lido direto do request.form
    # sem o WTForms de guarda: whitelist de caracteres no título (o mesmo
    # padrão de todos os campos de texto do app) e limite na descrição.
    title = (request.form.get('title') or '').strip() or None
    if title and (len(title) > 200 or not _PADRAO_TEXTO.match(title)):
        flash('Título inválido ou com mais de 200 caracteres.', 'danger')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))
    description = (request.form.get('description') or '').strip() or None
    if description and len(description) > 1000:
        flash('A descrição deve ter no máximo 1000 caracteres.', 'danger')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    classroom = None
    classroom_id = request.form.get('classroom_id', type=int)
    if classroom_id:
        classroom = db.session.get(Classroom, classroom_id)
        if not classroom or classroom.unity_id != current_unity_id():
            flash('Sala inválida para a unidade ativa.', 'danger')
            return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    # Agrupa por sala-alvo (a nova, se escolhida; senão a atual de cada uma)
    by_classroom = {}
    for m in targets:
        by_classroom.setdefault(classroom.id if classroom else m.classroom_id, []).append(m)

    updated, skipped = [], []
    voltaram_pending = 0
    criador_pendente_serie = current_user.has_explicit_permission(
        'reservation:create_pending')
    # Chaves (sala, docente, data) travadas, capturadas antes de qualquer
    # trava — os alvos foram carregados fora delas.
    # Horários LIDOS entram nas chaves (CodeRabbit #243, follow-up): o CAS
    # por membro casa sala/docente/data/status E horários — um edit
    # concorrente que commita horário entre a re-leitura e a escrita (o
    # SQLite ignora o FOR UPDATE e as travas de thread não cruzam processos)
    # não pode ser sobrescrito em silêncio.
    travadas = {m.id: (m.classroom_id, m.teacher_id, m.date,
                       m.start_time, m.end_time)
                for room_targets in by_classroom.values() for m in room_targets}

    def _abortar(mensagem):
        """Aborto do lote dentro das travas: o rollback solta os FOR UPDATE
        das re-leituras e os advisory locks transacionais ANTES de responder
        (achado do OCR no #243) e descarta o que o lote já tinha gravado — o
        aborto é do lote inteiro, como o teardown já fazia, só que na
        decisão de abortar. O redirect usa o id da rota: depois do rollback
        `res` expira, e reler um objeto que pode ser o próprio alvo apagado
        reabriria a janela que o aborto acabou de detectar."""
        db.session.rollback()
        flash(mensagem, 'warning')
        return redirect(url_for('reservations.series_manage',
                                reservation_id=reservation_id))

    with ExitStack() as stack:
        # Salas ORIGEM de cada alvo (chaves travadas, capturadas antes de
        # qualquer trava) entram junto com as DESTINO (CodeRabbit #243):
        # série e edit que trocam reservas de sala no mesmo dia formavam o
        # MESMO ciclo do FOR UPDATE do check_conflict do edit individual.
        # Ordem canônica por sala, datas ordenadas dentro de cada sala;
        # docentes por último, sempre depois das salas.
        por_sala = {}
        for sala, _, data, _, _ in travadas.values():
            por_sala.setdefault(sala, set()).add(data)
        for room_id, room_targets in by_classroom.items():
            for m in room_targets:
                por_sala.setdefault(room_id, set()).add(m.date)
        for sala in sorted(por_sala):
            stack.enter_context(slot_locks(sala, sorted(por_sala[sala])))
        stack.enter_context(teacher_locks(
            [(m.teacher_id, m.date)
             for room_targets in by_classroom.values() for m in room_targets]))
        # Re-leitura COM row lock de cada alvo (mesma razão do approve): um
        # edit concorrente não pode commitar entre a re-leitura e o commit do
        # lote. O resultado TEM de ser consumido (scalar_one) — execute()
        # sozinho não aplica o populate_existing: o objeto segue com os
        # valores do load até o Result ser consumido. Se sala/docente/data
        # mudaram desde o load, as chaves travadas já não são as da reserva —
        # aborta ANTES de qualquer escrita; alvo cancelado nesse intervalo
        # também (targets foi filtrado fora dos locks).
        # Row locks em ordem canônica — salas na MESMA ordem dos slot_locks
        # e alvos por id dentro de cada sala: em multi-processo (gunicorn +
        # PostgreSQL) os locks de processo não excluem outros workers, e
        # duas séries com conjuntos sobrepostos adquirindo FOR UPDATE em
        # ordens diferentes gerariam deadlock no banco (erro 500 em vez de
        # retry).
        # Ordem canônica GLOBAL por id (não por sala: duas séries com
        # parâmetros de sala diferentes agrupam diferente e os row locks
        # formariam ciclo mesmo com as salas ordenadas dentro do grupo).
        alvos_lidos = [m for room_targets in by_classroom.values()
                       for m in room_targets]
        for m in sorted(alvos_lidos, key=lambda r: r.id):
            # scalar_one_or_none: o alvo pode ter sido APAGADO desde o load
            # (exclusão permanente por outro fluxo) — aborta antes de
            # qualquer escrita.
            if db.session.execute(
                select(Reservation).where(Reservation.id == m.id)
                .with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none() is None:
                return _abortar('As reservas da série foram alteradas durante a '
                                'edição — tente de novo.')
        if any((m.classroom_id, m.teacher_id, m.date,
                m.start_time, m.end_time) != travadas[m.id]
               or m.status == 'cancelled'
               for room_targets in by_classroom.values() for m in room_targets):
            return _abortar('As reservas da série foram editadas ou canceladas durante '
                            'a alteração (docente, sala ou data mudaram) — tente de '
                            'novo.')
        for room_targets in by_classroom.values():
            for m in room_targets:
                start = new_start or m.start_time
                end = new_end or m.end_time
                allowed, msg = check_schedule_restrictions(m.date, start, end)
                if not allowed:
                    skipped.append((m, msg))
                    continue
                conflict = check_conflict(m.classroom_id if classroom is None else classroom.id,
                                          m.date, start, end, exclude_id=m.id)
                if conflict:
                    skipped.append((m, f'Sala ocupada por "{conflict.title}"'))
                    continue
                # Reserva muda de fato? Campos vazios mantêm o valor atual —
                # a edição sem nenhuma mudança não pode custar a aprovação.
                mudou = (m.start_time != start or m.end_time != end
                         or (classroom is not None
                             and m.classroom_id != classroom.id)
                         or (title is not None and m.title != title)
                         or (description is not None
                             and ((m.description or '').strip() or None) != description))
                # Docente sobreposto após a mudança → mesma regra da edição
                # individual: a reserva volta a PENDENTE para revisão. No
                # fluxo de professor (reservation:create_pending), a edição
                # que muda dados devolve à avaliação — a aprovação anterior
                # não cobre os dados novos. A checagem usa os horários
                # PROPOSTOS (start/end): validar a janela velha deixaria uma
                # movimentação 09–10h → 11–12h aprovada sobreposta à 11–12h
                # que o docente já tem.
                rebaixa = m.status == 'approved' and (
                    (criador_pendente_serie and mudou)
                    or (m.teacher_id and check_teacher_conflict(
                        m.teacher_id, m.date, start, end,
                        exclude_id=m.id)))
                if rebaixa:
                    voltaram_pending += 1
                # Escrita condicional (CAS do approve): no SQLite o FOR
                # UPDATE não trava a linha — um edit concorrente que mova o
                # membro (chaves DIFERENTES das travadas) commitaria entre a
                # re-leitura e o flush do lote, e a escrita cairia na
                # sala/docente NOVOS sem checagem. O UPDATE só toca a linha
                # com as chaves travadas e não cancelada; rowcount 0 aborta
                # o lote inteiro.
                valores = {'start_time': start, 'end_time': end}
                if title:
                    valores['title'] = title
                if description:
                    valores['description'] = description
                if classroom:
                    valores['classroom_id'] = classroom.id
                    valores['unity_id'] = classroom.unity_id
                if rebaixa:
                    valores['status'] = 'pending'
                resultado = db.session.execute(
                    update(Reservation)
                    .where(Reservation.id == m.id,
                           Reservation.status != 'cancelled',
                           # Status lido no CAS também: no SQLite (FOR UPDATE
                           # ignorado) um approve pode commitar approved no
                           # intervalo re-leitura→escrita — sem esta chave o
                           # lote moveria a reserva aprovada para a sala nova
                           # mantendo o status (CodeRabbit #243).
                           Reservation.status == m.status,
                           Reservation.classroom_id == travadas[m.id][0],
                           Reservation.teacher_id == travadas[m.id][1],
                           Reservation.date == travadas[m.id][2],
                           # Horários no CAS também (follow-up do #243): o
                           # lote nunca sobrescreve um edit concorrente que
                           # commitou entre a re-leitura e a escrita.
                           Reservation.start_time == travadas[m.id][3],
                           Reservation.end_time == travadas[m.id][4])
                    .values(**valores))
                if resultado.rowcount != 1:
                    return _abortar('As reservas da série foram editadas durante a '
                                    'alteração — tente de novo.')
                updated.append(m)
        db.session.commit()

    if updated:
        flash(f'{len(updated)} reservas da série atualizadas.', 'success')
    if voltaram_pending:
        flash(f'{voltaram_pending} reserva(s) da série voltaram a PENDENTE: '
              f'aguardando nova aprovação.', 'warning')
    if skipped:
        datas = ', '.join(m.date.strftime('%d/%m') for m, _ in skipped)
        flash(f'{len(skipped)} reserva(s) não alterada(s) ({datas}).', 'warning')
    if not updated and not skipped:
        flash('Nenhuma alteração a aplicar.', 'info')
    return redirect(url_for('reservations.series_manage', reservation_id=res.id))

@bp.route('/<int:reservation_id>/series/delete', methods=['POST'])
@login_required
def series_delete(reservation_id):
    """Cancela ou exclui em lote as reservas selecionadas da série (modo
    pelo campo mode), respeitando a permissão de cada ação."""
    res = _get_reservation_scoped(reservation_id)
    _check_series_view_access(res)

    mode = request.form.get('mode')
    selected = _selected_series_members(res)
    if not selected:
        flash('Selecione ao menos uma reserva da série.', 'warning')
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    today = date.today()

    if mode == 'delete':
        # Exclusão permanente: mesmo critério da exclusão individual (admin)
        if not current_user.has_permission('reservation:delete_all'):
            abort(403)
        for m in selected:
            # Aviso de exclusão antes de apagar: a FK da notificação apagaria
            # em cascata junto com a reserva (ação do próprio criador não avisa).
            notificar_exclusao(m, ator_id=current_user.id)
            db.session.delete(m)
        db.session.commit()
        flash(f'{len(selected)} reserva(s) da série excluída(s) permanentemente.', 'success')
        if any(m.id == res.id for m in selected):
            return redirect(url_for('reservations.all_reservations')
                            if current_user.has_permission('reservation:read_all')
                            else url_for('reservations.my_reservations'))
        return redirect(url_for('reservations.series_manage', reservation_id=res.id))

    # Cancelamento (soft) — mesma regra da rota individual de cancelamento
    is_admin_cancel = current_user.has_permission('reservation:cancel_all')
    if not (is_admin_cancel or (current_user.has_permission('reservation:cancel_own')
                                and res.user_id == current_user.id)):
        abort(403)

    cancelled, skipped_past, skipped_other = 0, 0, 0
    for m in selected:
        if m.status == 'cancelled':
            continue
        if m.date < today and not is_admin_cancel:
            skipped_past += 1
            continue
        if not is_admin_cancel and m.user_id != current_user.id:
            skipped_other += 1
            continue
        status_anterior = m.status
        m.status = 'cancelled'
        # Cada criador de reserva cancelada por outro usuário é avisado;
        # as do próprio ator saem sem aviso (nada de auto-notificação).
        notificar_mudanca_status(m, status_anterior, ator_id=current_user.id)
        cancelled += 1
    db.session.commit()

    flash(f'{cancelled} reserva(s) da série cancelada(s).', 'info')
    if skipped_past:
        flash(f'{skipped_past} reserva(s) passada(s) não cancelada(s) — apenas quem '
              'tem cancelamento global pode cancelar reservas passadas.', 'warning')
    if skipped_other:
        flash(f'{skipped_other} reserva(s) de outro usuário não cancelada(s).', 'warning')
    return redirect(url_for('reservations.series_manage', reservation_id=res.id))


def _selected_series_members(res):
    """Reservas do formulário (ids em 'selected') limitadas à série da reserva.

    O filtro pelo grupo é o que impede que ids arbitrários de reservas fora da
    série sejam editados/excluídos via POST forjado.
    """
    _, members = _series_members(res)
    by_id = {m.id: m for m in members}
    ids = {v for v in request.form.getlist('selected') if str(v).isdigit()}
    return [by_id[int(i)] for i in ids if int(i) in by_id]



# O relatório de Salas e Reservas ganhou blueprint próprio (app/blueprints/
# relatorios.py) e menu próprio após a Agenda. A URL antiga continua viva.
@bp.route('/relatorio')
@login_required
def relatorio_redirecionar():
    """Encaminha a URL antiga do relatório para o Relatório Geral."""
    return redirect(url_for('relatorios.geral', **request.args))
