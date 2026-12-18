"""Permissões visuais de reserva: card do calendário sem 403 e edição
própria sem edit_all.

- A API de eventos do calendário só envia `url` a quem pode abrir o detalhe
  (read_all, criador ou professor designado) — sem ela o card é informativo;
  antes, o clique levava qualquer usuário sem read_all ao 403 do detalhe.
- O botão Editar do detalhe aparece para o DONO (a rota já o permitia via
  require_permission_or_owner) — aprovada ou pendente; só quem tem edit_all
  edita de terceiros, e passadas continuam histórico sem botão.
"""
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta

from app import create_app
from app.config import Config
from app.extensions import db
from app.models import (Classroom, Course, Permission, Reservation, Role,
                        RoomCategory, Unity, User)

SENHA = 'SenhaForte123'


class TestConfig(Config):
    SECRET_KEY = 'chave-de-teste-nao-usar-o-valor-dev'
    TESTING = True
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False


class PermissoesVisuaisTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        TestConfig.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + self.db_path.replace('\\', '/')
        self.app = create_app(TestConfig)
        self.app.config['SESSION_COOKIE_SECURE'] = False
        self.client = self.app.test_client()

        with self.app.app_context():
            db.create_all()
            unity = Unity(name='Unidade Centro', code='CTR', is_active=True)
            db.session.add(unity)
            db.session.flush()
            self.unity_id = unity.id

            # Papel básico: cria e lê as próprias — sem read_all nem edit_all
            perms_basicas = [
                Permission(code='reservation:create', module='reservation', action='create'),
                Permission(code='reservation:read_own', module='reservation', action='read_own'),
                Permission(code='reservation:cancel_own', module='reservation', action='cancel_own'),
            ]
            db.session.add_all(perms_basicas)
            perms_gestor = [
                Permission(code='reservation:read_all', module='reservation', action='read_all'),
                Permission(code='reservation:edit_all', module='reservation', action='edit_all'),
            ]
            db.session.add_all(perms_gestor)
            perms_cancel = [
                Permission(code='reservation:cancel_all', module='reservation', action='cancel_all'),
                perms_gestor[0],  # read_all compartilhado (código é único)
            ]
            db.session.add_all(perms_cancel)
            db.session.flush()
            papel_basico = Role(name='basico_teste', label='Básico Teste',
                                permissions=perms_basicas)
            papel_gestor = Role(name='gestor_teste', label='Gestor Teste',
                                permissions=perms_gestor)
            papel_cancel = Role(name='cancel_teste', label='Cancelador Teste',
                                permissions=perms_cancel)
            db.session.add_all([papel_basico, papel_gestor, papel_cancel])
            db.session.flush()

            def criar_usuario(email, nome, papel, profile_type='employee'):
                u = User(email=email, full_name=nome, role='room',
                         profile_type=profile_type, role_id=papel.id,
                         unities=[unity], force_password_change=False,
                         is_active_user=True)
                u.set_password(SENHA)
                db.session.add(u)
                return u

            self.criador = criar_usuario('criador@escola.edu', 'Criador Silva',
                                         papel_basico)
            self.outro = criar_usuario('outro@escola.edu', 'Outro Almeida',
                                       papel_basico)
            self.gestor = criar_usuario('gestor@escola.edu', 'Gestor Dias',
                                        papel_gestor)
            self.adm = criar_usuario('adm@escola.edu', 'Adm Rocha',
                                     papel_cancel)
            self.professor = criar_usuario('prof@escola.edu', 'Prof Souza',
                                           papel_basico, profile_type='teacher')
            db.session.flush()

            categoria = RoomCategory(name='Sala de Aula', code='SA')
            db.session.add(categoria)
            db.session.flush()
            self.sala = Classroom(name='Sala 101', code='S101', capacity=30,
                                  category_id=categoria.id, unity_id=unity.id)
            db.session.add(self.sala)
            db.session.flush()
            self.sala_id = self.sala.id
            self.curso = Course(name='Curso Permissão', code='CP',
                                unity_id=unity.id)
            db.session.add(self.curso)
            db.session.flush()
            self.curso_id = self.curso.id

            self.dia = date.today() + timedelta(days=7)
            if self.dia.weekday() >= 5:  # evita fim de semana
                self.dia += timedelta(days=2)

            self.reserva = Reservation(
                user_id=self.criador.id, classroom_id=self.sala.id,
                teacher_id=self.professor.id, title='Aula de Permissão',
                date=self.dia, start_time=time(9, 0), end_time=time(10, 0),
                status='approved', unity_id=unity.id)
            db.session.add(self.reserva)
            db.session.commit()
            self.reserva_id = self.reserva.id
            self.ids = {
                'criador': self.criador.id, 'outro': self.outro.id,
                'gestor': self.gestor.id, 'professor': self.professor.id,
                'adm': self.adm.id,
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        for suffix in ('', '-wal', '-shm'):
            path = self.db_path + suffix
            if os.path.exists(path):
                os.remove(path)

    def _login(self, email):
        resposta = self.client.post('/login', data={'email': email,
                                                    'password': SENHA},
                                    follow_redirects=True)
        self.assertEqual(resposta.status_code, 200)
        return resposta

    def _eventos(self):
        inicio = (self.dia - timedelta(days=1)).isoformat()
        fim = (self.dia + timedelta(days=1)).isoformat()
        resposta = self.client.get(
            f'/calendar/api/events?initialDate={inicio}&finalDate={fim}')
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_json()

    # ---------- Card do calendário: url só para quem pode abrir ----------

    def test_sem_read_all_card_de_terceiro_nao_tem_url(self):
        # Sem read_all e sem vínculo: o card é informativo — sem url, sem
        # clique que terminaria no 403 do detalhe.
        self._login('outro@escola.edu')
        eventos = self._eventos()
        self.assertEqual(len(eventos), 1)
        self.assertIsNone(eventos[0]['url'])

    def test_dono_recebe_url_do_card(self):
        self._login('criador@escola.edu')
        eventos = self._eventos()
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]['url'], f'/reservations/{self.reserva_id}')

    def test_professor_designado_recebe_url_do_card(self):
        # O vínculo de professor designado também abre o detalhe (mesma regra
        # da rota de detalhe).
        self._login('prof@escola.edu')
        eventos = self._eventos()
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]['url'], f'/reservations/{self.reserva_id}')

    def test_com_read_all_recebe_url_do_card(self):
        self._login('gestor@escola.edu')
        eventos = self._eventos()
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]['url'], f'/reservations/{self.reserva_id}')

    def test_url_enviada_abre_o_detalhe_sem_403(self):
        # A url que a API devolve ao dono é navegável: o detalhe responde 200.
        self._login('criador@escola.edu')
        resposta = self.client.get(f'/reservations/{self.reserva_id}')
        self.assertEqual(resposta.status_code, 200)

    # ---------- Editar a própria reserva sem edit_all ----------

    def test_dono_sem_edit_all_ve_botao_editar(self):
        self._login('criador@escola.edu')
        pagina = self.client.get(f'/reservations/{self.reserva_id}') \
            .get_data(as_text=True)
        self.assertIn('bi-pencil me-1', pagina)

    def test_terceiro_sem_read_all_nao_abre_o_detalhe(self):
        # O card sem url não navega — e o detalhe segue fechado (403).
        self._login('outro@escola.edu')
        resposta = self.client.get(f'/reservations/{self.reserva_id}')
        self.assertEqual(resposta.status_code, 403)

    def test_dono_ve_botao_editar_em_pendente(self):
        with self.app.app_context():
            pendente = Reservation(
                user_id=self.ids['criador'], classroom_id=self.sala_id,
                title='Aula Pendente', date=self.dia,
                start_time=time(11, 0), end_time=time(12, 0),
                status='pending', unity_id=self.unity_id)
            db.session.add(pendente)
            db.session.commit()
            id_pendente = pendente.id
        self._login('criador@escola.edu')
        pagina = self.client.get(f'/reservations/{id_pendente}') \
            .get_data(as_text=True)
        self.assertIn('bi-pencil me-1', pagina)

    def test_gestor_ve_botao_editar_em_pendente(self):
        # Quem tem edit_all também edita pendentes pelo detalhe (antes o botão
        # só existia em aprovadas — pendentes eram editáveis só pela listagem).
        with self.app.app_context():
            pendente = Reservation(
                user_id=self.ids['criador'], classroom_id=self.sala_id,
                title='Aula Pendente 2', date=self.dia,
                start_time=time(13, 0), end_time=time(14, 0),
                status='pending', unity_id=self.unity_id)
            db.session.add(pendente)
            db.session.commit()
            id_pendente = pendente.id
        self._login('gestor@escola.edu')
        pagina = self.client.get(f'/reservations/{id_pendente}') \
            .get_data(as_text=True)
        self.assertIn('bi-pencil me-1', pagina)

    def test_reserva_passada_nao_tem_botao_editar_para_ninguem(self):
        with self.app.app_context():
            passada = Reservation(
                user_id=self.ids['criador'], classroom_id=self.sala_id,
                title='Aula Passada', date=date.today() - timedelta(days=3),
                start_time=time(9, 0), end_time=time(10, 0),
                status='approved', unity_id=self.unity_id)
            db.session.add(passada)
            db.session.commit()
            id_passada = passada.id
        self._login('gestor@escola.edu')
        pagina = self.client.get(f'/reservations/{id_passada}') \
            .get_data(as_text=True)
        self.assertNotIn('bi-pencil me-1', pagina)

    def test_dono_sem_edit_all_edita_pela_rota(self):
        # A rota sempre permitiu o dono (require_permission_or_owner) — o
        # botão é que não aparecia. O fluxo completo de ponta a ponta:
        self._login('criador@escola.edu')
        resposta = self.client.post(
            f'/reservations/{self.reserva_id}/edit',
            data={'classroom': self.sala_id, 'course': self.curso_id,
                  'teacher': self.ids['professor'],
                  'title': 'Aula de Permissão Editada', 'description': '',
                  'date': self.dia.isoformat(), 'start_time': '09:00',
                  'end_time': '10:00'},
            follow_redirects=True)
        self.assertIn('Reserva atualizada com sucesso',
                      resposta.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(Reservation, self.reserva_id).title,
                             'Aula de Permissão Editada')

    # ---------- Cancelar a própria pendência (e pendências de terceiros) ----

    def _criar_pendente(self, inicio, fim, titulo):
        with self.app.app_context():
            pendente = Reservation(
                user_id=self.ids['criador'], classroom_id=self.sala_id,
                title=titulo, date=self.dia,
                start_time=time(inicio), end_time=time(fim),
                status='pending', unity_id=self.unity_id)
            db.session.add(pendente)
            db.session.commit()
            return pendente.id

    def test_dono_com_cancel_own_ve_cancelar_em_pendente(self):
        # Antes o botão só existia em aprovadas — a pendência própria ficava
        # presa até o cancelamento automático (a rota já permitia o dono).
        id_pendente = self._criar_pendente(11, 12, 'Pendente Cancelável')
        self._login('criador@escola.edu')
        pagina = self.client.get(f'/reservations/{id_pendente}') \
            .get_data(as_text=True)
        self.assertIn('Cancelar Reserva', pagina)
        # O aviso de pendente não promete liberar sala que não estava ocupada.
        self.assertIn('deixará de aguardar aprovação', pagina)

    def test_sem_cancel_all_nao_ve_cancelar_em_pendente_de_terceiro(self):
        # Gestor com read_all/edit_all mas SEM cancel_all: pendência de
        # terceiro não tem botão de cancelar (cancel_own é só para as próprias).
        id_pendente = self._criar_pendente(15, 16, 'Pendente Alheia')
        self._login('gestor@escola.edu')
        pagina = self.client.get(f'/reservations/{id_pendente}') \
            .get_data(as_text=True)
        self.assertNotIn('Cancelar Reserva', pagina)

    def test_com_cancel_all_ve_cancelar_em_pendente_de_terceiro(self):
        id_pendente = self._criar_pendente(16, 17, 'Pendente Alheia 2')
        self._login('adm@escola.edu')
        pagina = self.client.get(f'/reservations/{id_pendente}') \
            .get_data(as_text=True)
        self.assertIn('Cancelar Reserva', pagina)

    def test_dono_cancela_pendente_pela_rota(self):
        id_pendente = self._criar_pendente(17, 18, 'Pendente Cancelada')
        self._login('criador@escola.edu')
        resposta = self.client.post(f'/reservations/{id_pendente}/cancel',
                                    follow_redirects=True)
        self.assertIn('Reserva cancelada.', resposta.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(Reservation, id_pendente).status,
                             'cancelled')

    def test_dono_ve_cancelar_em_aprovada(self):
        # Comportamento anterior preservado: aprovada própria segue com botão.
        self._login('criador@escola.edu')
        pagina = self.client.get(f'/reservations/{self.reserva_id}') \
            .get_data(as_text=True)
        self.assertIn('Cancelar Reserva', pagina)
        self.assertIn('A sala ficará livre', pagina)


if __name__ == '__main__':
    unittest.main()
