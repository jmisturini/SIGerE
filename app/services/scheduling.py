"""Serviço central de agendamento — validações e gravação atômica de reservas.

Ponto único para as regras de reserva (conflito de sala/docente, feriados,
domingos e sábado após 18h) e para a proteção da condição de corrida entre a
checagem de conflito e o INSERT (padrão TOCTOU: duas requisições leem "sala
livre" simultaneamente e ambas gravam).

Mecanismos de proteção por ambiente:
- Todos os bancos: lock de processo por (sala, data) e por (docente, data) —
  serializa a janela checagem→gravação entre threads do mesmo processo.
- PostgreSQL: adicionalmente `SELECT ... FOR UPDATE` nas queries de conflito
  e advisory lock transacional nas duas dimensões, cobrindo múltiplos
  processos.
- SQLite: o lock de processo é o mecanismo efetivo (o banco já serializa
  escritas entre processos no nível do arquivo).

Ordem de aquisição em TODA gravação DOS FLUXOS WEB (blueprints): primeiro os
locks de sala, depois os de docente. Quem segura lock de docente nunca espera
por lock de sala — o ciclo clássico entre as duas dimensões fica impossível.

Comandos CLI que gravam reservas (importação legada, seed de demo, utilitários
administrativos) NÃO adquirem esses locks — e os locks de processo não
atravessam processos: são procedimentos offline, que precisam rodar sem
tráfego concorrente (só os advisory locks do PostgreSQL os cobririam).
"""
import threading
from contextlib import contextmanager
from datetime import datetime, time, timedelta

from sqlalchemy import text

from app.extensions import db
from app.models import Reservation, Holiday, EVENT_RESERVATION_CANCELLED
from app.unity_context import current_unity_id

# ── Locks por (sala, data) e por (docente, data) ─────────────────────────────
_slot_locks = {}
_teacher_locks = {}
_locks_guard = threading.Lock()

# Limite do intervalo da repetição de reservas (protege contra lotes enormes
# de Inserts e contra telas que iterariam milhares de dias).
MAX_REPEAT_RANGE_DAYS = 180


def _lock_key(classroom_id, d):
    date_str = d.isoformat() if hasattr(d, 'isoformat') else str(d)
    return (classroom_id, date_str)


def _teacher_key(teacher_id, d):
    date_str = d.isoformat() if hasattr(d, 'isoformat') else str(d)
    return (teacher_id, date_str)


@contextmanager
def _travar_chaves(keys, tabela_locks, prefixo_advisory):
    """Corpo comum das duas dimensões de lock: RLocks por chave em ordem
    canônica (serializa a janela checagem→gravação entre threads do mesmo
    processo) e, no PostgreSQL, advisory locks transacionais com o prefixo
    da dimensão (liberados no commit/rollback da transação da requisição)."""
    def _acquire_all():
        with _locks_guard:
            return [tabela_locks.setdefault(k, threading.RLock()) for k in keys]

    acquired = []
    try:
        for lock in _acquire_all():
            lock.acquire()
            acquired.append(lock)
        if db.engine.name == 'postgresql':
            for id_, date_str in keys:
                db.session.execute(text(
                    'SELECT pg_advisory_xact_lock(hashtext(:k)::bigint)'),
                    {'k': f'{prefixo_advisory}:{id_}:{date_str}'})
        yield
    finally:
        for lock in reversed(acquired):
            lock.release()


@contextmanager
def slot_locks(classroom_id, dates):
    """Context manager: trava todas as (sala, data) envolvidas na operação.

    As chaves são adquiridas em ordem canônica para evitar deadlock quando
    uma operação em lote cruza datas com outra operação concorrente.
    """
    keys = sorted({_lock_key(classroom_id, d) for d in dates})
    with _travar_chaves(keys, _slot_locks, 'reserva'):
        yield


@contextmanager
def teacher_locks(pares):
    """Context manager: trava todas as (docente, data) envolvidas na
    operação — fecha a dimensão docente da corrida TOCTOU: duas gravações
    simultâneas em salas DIFERENTES, mesmo docente e mesma janela, passavam
    ambas pela checagem de professor e gravavam sobreposição (ou estouravam
    o limite diário), pois o slot lock cobre só (sala, data) (#234).

    `pares` são duplas (teacher_id, date); ids falsy (reserva sem docente)
    são filtrados — sem docente, nada a travar. Mesmo mecanismo e ordem
    canônica do slot_locks; a chamada vem SEMPRE depois dos locks de sala.
    """
    keys = sorted({_teacher_key(t, d) for t, d in pares if t})
    if not keys:
        yield
        return
    with _travar_chaves(keys, _teacher_locks, 'docente'):
        yield


# ── Validações ───────────────────────────────────────────────────────────────

def check_conflict(classroom_id, reservation_date, start_time, end_time,
                   exclude_id=None):
    """Sala já possui reserva aprovada sobreposta no dia? (janela semiaberta:
    fim == início do outro NÃO conflita)."""
    query = Reservation.query.filter(
        Reservation.classroom_id == classroom_id,
        Reservation.date == reservation_date,
        Reservation.status == 'approved',
        Reservation.start_time < end_time,
        Reservation.end_time > start_time
    )
    if exclude_id:
        query = query.filter(Reservation.id != exclude_id)
    # FOR UPDATE: trava as linhas conflitantes (efetivo em PostgreSQL;
    # ignorado pelo dialeto SQLite).
    return query.with_for_update(of=Reservation).first()


def check_teacher_conflict(teacher_id, reservation_date, start_time, end_time,
                           exclude_id=None, somente_aprovadas=False):
    """Docente já possui reserva sobreposta no dia?

    Por padrão conta aprovadas E pendentes — a checagem de criação/edição
    usa as duas: a pendente também é sinal de conflito do docente. A
    REVALIDAÇÃO na aprovação passa somente_aprovadas=True: contar pendentes
    bloquearia para sempre duas pendências sobrepostas do mesmo docente
    (cada aprovação esperaria a outra), então o gate espelha a conferência
    de sala, que também olha só aprovadas. Na aprovação o retorno não é mais
    bloqueio categórico: sobreposição de docente é decisão do gestor — sem a
    confirmação explícita do POST a pendência permanece; com ela, aprova.
    """
    status = ['approved'] if somente_aprovadas else ['approved', 'pending']
    query = Reservation.query.filter(
        Reservation.teacher_id == teacher_id,
        Reservation.date == reservation_date,
        Reservation.status.in_(status),
        Reservation.start_time < end_time,
        Reservation.end_time > start_time
    )
    if exclude_id:
        query = query.filter(Reservation.id != exclude_id)
    return query.first()


# ── Regra de carga docente ───────────────────────────────────────────────────
# Mais de TEACHER_DAILY_RESERVATION_LIMIT reservas ativas (aprovadas +
# pendentes) do mesmo docente no dia leva a reserva nova/editada a PENDENTE
# para avaliação — a agenda do professor ficou carregada demais.

TEACHER_DAILY_RESERVATION_LIMIT = 2


def count_teacher_reservations(teacher_id, reservation_date, exclude_id=None):
    """Reservas ativas (approved/pending) do docente no dia — base da regra
    de carga diária. Ainda não gravada na seção crítica, contar com exclude_id
    da própria reserva na edição; na criação ela ainda não existe no banco."""
    query = Reservation.query.filter(
        Reservation.teacher_id == teacher_id,
        Reservation.date == reservation_date,
        Reservation.status.in_(['approved', 'pending']),
    )
    if exclude_id:
        query = query.filter(Reservation.id != exclude_id)
    return query.count()


def teacher_exceeds_daily_limit(teacher_id, reservation_date, exclude_id=None):
    """True se a reserva em julgamento leva o docente além do limite diário:
    já existem TEACHER_DAILY_RESERVATION_LIMIT reservas ativas dele no dia
    (esta nova completa mais de LIMIT)."""
    return count_teacher_reservations(teacher_id, reservation_date,
                                      exclude_id) >= TEACHER_DAILY_RESERVATION_LIMIT


def check_schedule_restrictions(res_date, start_time, end_time=None,
                                holidays=None):
    """Regras de calendário: domingos, feriados cadastrados na unidade e
    sábado após 18:00 (o fim da reserva também deve caber até 18:00).

    `holidays` é opcional: {data: nome} de feriados ATIVOS pré-carregados
    (o repeat em lote os pré-carrega para não consultar o banco por data);
    sem ele, o feriado da unidade é consultado aqui.
    """
    unity_id = current_unity_id()  # feriados são cadastrados por unidade
    if isinstance(res_date, str):
        try:
            res_date = datetime.strptime(res_date, '%Y-%m-%d').date()
        except ValueError:
            pass

    weekday = res_date.weekday()

    # 1. Block Sundays
    if weekday == 6:
        return False, "Reservas não podem ser agendadas aos domingos."

    # 2. Block Holidays (pré-carregados ou consulta)
    if holidays is not None:
        # Testa MEMBRO (não a verdade do nome): feriado com nome vazio
        # (importação sem validação) tem de bloquear igual à consulta (CodeRabbit #243).
        if res_date in holidays:
            return False, f"Reservas não podem ser agendadas em feriados ({holidays[res_date]})."
    else:
        holiday = Holiday.query.filter_by(date=res_date, is_active=True,
                                          unity_id=unity_id).first()
        if holiday:
            return False, f"Reservas não podem ser agendadas em feriados ({holiday.name})."

    # 3. Block Saturday Nights (after 18:00 — início OU término após 18h)
    if weekday == 5:
        late_start = start_time is not None and start_time >= time(18, 0)
        late_end = end_time is not None and end_time > time(18, 0)
        if late_start or late_end:
            return False, "Aos sábados, as reservas são permitidas apenas pela manhã e tarde (até 18:00)."

    return True, ""


# ── Cancelamento automático de pendências ────────────────────────────────────
# Pendência sem aprovação até 1 hora antes do início vira cancelada: a esta
# altura uma aprovação tardia não tem mais função prática (avisos de 1h já
# teriam saído para os participantes de uma reserva que ninguém confirmou).
ANTECEDENCIA_AUTOCANCEL = timedelta(hours=1)


def autocancelar_pendentes(agora=None, dry_run=False):
    """Cancela as reservas pending não aprovadas até ANTECEDENCIA_AUTOCANCEL
    (1h) antes do início — inclui as cujo início já passou (timer parado ou
    fim de semana: pendência vencida nunca mais será aprovada).

    Cada cancelamento avisa o criador pelo mesmo aviso de mudança de status
    dos cancelamentos manuais (notificar_mudanca_status), com o motivo do
    cancelamento automático no corpo — é uma ação do sistema, então o criador
    sempre recebe (não há ator). Com dry_run=True nada é gravado, mas a
    prévia conta os avisos exatamente como a execução real os criaria.
    A gravação revalida o status no próprio UPDATE (só pendência vira
    cancelada), então uma reserva aprovada por outra sessão durante a
    varredura não é sobrescrita. Retorna estatísticas para o log do comando;
    idempotente (rodar de novo não faz nada — as pendências vencidas já
    saíram da fila).
    """
    # Import local: notifications importa este módulo (count_teacher_reservations).
    from app.services.notifications import (_MILESTONE_STATUS,
                                            _notificacao_existente,
                                            notificar_mudanca_status)

    agora = agora or datetime.now()
    limite = agora + ANTECEDENCIA_AUTOCANCEL
    stats = {'avaliadas': 0, 'canceladas': 0, 'avisos': 0}

    # Candidatos pré-filtrados por data (portátil SQLite/PostgreSQL); o corte
    # fino por (data, hora de início) é feito em Python no combine.
    candidatos = Reservation.query.filter(
        Reservation.status == 'pending',
        Reservation.date <= limite.date(),
    ).all()

    for reservation in candidatos:
        inicio = datetime.combine(reservation.date, reservation.start_time)
        if inicio > limite:
            continue
        stats['avaliadas'] += 1
        if dry_run:
            stats['canceladas'] += 1
            # Elegibilidade do aviso, sem gravar: mesmo critério da função
            # de notificação (criador ativo e sem aviso de cancelamento).
            criador = reservation.user
            if (criador is not None and criador.is_active_user
                    and not _notificacao_existente(
                        criador.id, reservation.id, _MILESTONE_STATUS,
                        EVENT_RESERVATION_CANCELLED)):
                stats['avisos'] += 1
            continue
        # Revalidação atômica na gravação: entre a consulta dos candidatos e
        # aqui a reserva pode ter sido aprovada em outra sessão — ou remarcada
        # (editar muda date/start_time mantendo pending). O filtro repete id,
        # status E o horário avaliado: só cancela quem continua sendo a
        # pendência vencida, e o rowcount diz se a linha mudou ('fetch'
        # espelha o novo status na instância da sessão para o aviso).
        afetadas = Reservation.query.filter(
            Reservation.id == reservation.id,
            Reservation.status == 'pending',
            Reservation.date == reservation.date,
            Reservation.start_time == reservation.start_time,
        ).update({'status': 'cancelled'}, synchronize_session='fetch')
        if not afetadas:
            continue
        stats['canceladas'] += 1
        stats['avisos'] += notificar_mudanca_status(
            reservation, 'pending',
            motivo='Não houve aprovação até 1 hora antes do horário agendado.')

    if not dry_run:
        db.session.commit()
    return stats
