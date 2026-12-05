import io
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import mail
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from rest_framework.test import APITestCase

from bomberos.models import Modulo, Tenant, TenantModulo, UserProfile
from cursos.models import (
    Alternativa, AvanceLeccion, Curso, Evaluacion, Inscripcion, Intento, IntentoExtra, Leccion,
    MensajeCurso, Pregunta, ProgresoVideo, RecordatorioEnviado, RegistroAuditoria,
)
from cursos.permissions import roles_de


class CursosBase(APITestCase):
    """Setup común: seed CALMA (16 lecciones, 36 preguntas) + usuarios con tenant y grupos."""

    def crear_usuario(self, username, rut, grupos=(), **extra):
        user = User.objects.create_user(username=username, email=f'{username}@test.cl',
                                        password='pass1234', **extra)
        UserProfile.objects.create(user=user, tenant=self.tenant, rut=rut, nombres=username.capitalize(),
                                   apellido_paterno='Prueba', cia='3')
        for g in grupos:
            user.groups.add(Group.objects.get(name=g))
        return user

    def setUp(self):
        self.tenant = Tenant.objects.create(nombre='Tercera Compañía', subdominio='tercera')
        call_command('seed_calma', verbosity=0)
        self.curso = Curso.objects.get(titulo='Programa CALMA')
        self.ev = Evaluacion.objects.get(curso=self.curso)
        self.lecciones = list(
            Leccion.objects.filter(modulo__curso=self.curso).order_by('modulo__orden', 'orden'))

        self.alumno = self.crear_usuario('alumno', '1-9', ['cursos_alumno'])
        self.profesor = self.crear_usuario('profesor', '2-7', ['cursos_alumno', 'cursos_profesor'])
        self.otro_profesor = self.crear_usuario('ajeno', '3-5', ['cursos_profesor'])
        self.admin = self.crear_usuario('admin', '4-3', ['cursos_alumno', 'cursos_profesor', 'cursos_admin'])
        self.curso.profesores.add(self.profesor)
        for u in (self.alumno, self.profesor, self.admin):
            Inscripcion.objects.create(usuario=u, curso=self.curso)

    # utilidades
    def login(self, user):
        self.client.force_authenticate(user)

    def completar_todas(self, user):
        for lec in self.lecciones:
            AvanceLeccion.objects.get_or_create(usuario=user, leccion=lec)

    def ver_video(self, user, leccion, pct=1.0, duracion=100):
        """Deja registrado un progreso válido (pct de la duración) para poder completar la lección."""
        ProgresoVideo.objects.update_or_create(
            usuario=user, leccion=leccion,
            defaults={'segundos_max': duracion * pct, 'duracion': duracion})

    def completar_api(self, lec, user=None):
        """Ve el video completo y completa la lección por la API."""
        user = user or self.alumno
        self.ver_video(user, lec)
        return self.client.post(f'/api/cursos/lessons/{lec.id}/complete/')

    def rendir(self, user, aciertos):
        """Inicia y envía un intento con exactamente `aciertos` respuestas correctas."""
        self.login(user)
        r = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        self.assertEqual(r.status_code, 200, r.data)
        respuestas = {}
        for i, p in enumerate(r.data['preguntas']):
            alts = Alternativa.objects.filter(pregunta_id=p['id'])
            elegir = alts.filter(es_correcta=i < aciertos).first()
            respuestas[str(p['id'])] = elegir.id
        return self.client.post(f'/api/cursos/attempts/{r.data["intento_id"]}/submit/',
                                {'respuestas': respuestas}, format='json')


class SeedTests(CursosBase):
    def test_seed_estructura_e_idempotente(self):
        self.assertEqual(self.curso.modulos.count(), 6)
        self.assertEqual(len(self.lecciones), 16)
        self.assertEqual(self.ev.preguntas.count(), 36)
        self.assertEqual((self.ev.nota_minima_pct, self.ev.intentos_max), (70, 2))
        self.assertTrue(TenantModulo.objects.filter(tenant=self.tenant, modulo__clave='cursos',
                                                    is_active=True).exists())
        call_command('seed_calma', verbosity=0)
        self.assertEqual(Curso.objects.count(), 1)
        self.assertEqual(Leccion.objects.count(), 16)
        self.assertEqual(Pregunta.objects.count(), 36)
        self.assertEqual(Modulo.objects.filter(clave='cursos').count(), 1)

    def test_seed_demo_users(self):
        call_command('seed_calma', '--demo-users', verbosity=0)
        call_command('seed_calma', '--demo-users', verbosity=0)
        admin = UserProfile.objects.get(rut='33333333-3').user
        self.assertEqual(roles_de(admin), ['alumno', 'profesor', 'admin'])
        self.assertTrue(UserProfile.objects.get(rut='11111111-1').user.check_password('cursos1234'))
        self.assertTrue(self.curso.profesores.filter(bombero__rut='22222222-2').exists())
        self.assertTrue(Inscripcion.objects.filter(usuario=admin, curso=self.curso).exists())


class LeccionesTests(CursosBase):
    def test_modulo_cursos_inactivo_da_403(self):
        TenantModulo.objects.filter(tenant=self.tenant, modulo__clave='cursos').update(is_active=False)
        self.login(self.alumno)
        self.assertEqual(self.client.get('/api/cursos/courses/').status_code, 403)

    def test_orden_y_bloqueo_secuencial_cruzando_modulos(self):
        self.login(self.alumno)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['preview'])
        planas = [l for m in r.data['modulos'] for l in m['lecciones']]
        self.assertEqual([l['id'] for l in planas], [l.id for l in self.lecciones])
        self.assertEqual([l['bloqueada'] for l in planas], [False] + [True] * 15)
        self.assertEqual(r.data['siguiente_leccion_id'], self.lecciones[0].id)

        # Completar hasta la última del módulo 1 desbloquea la primera del módulo siguiente.
        for lec in self.lecciones[:5]:
            self.assertEqual(self.completar_api(lec).status_code, 200)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        planas = [l for m in r.data['modulos'] for l in m['lecciones']]
        self.assertEqual([l['bloqueada'] for l in planas[:7]], [False] * 6 + [True])
        self.assertEqual(r.data['estado_alumno'], 'en_curso')

    def test_leccion_bloqueada_no_expone_url_y_complete_da_400(self):
        self.login(self.alumno)
        bloqueada = self.lecciones[1]
        r = self.client.get(f'/api/cursos/lessons/{bloqueada.id}/')
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('video_url', r.data)
        self.assertNotIn('archivo_url', r.data)
        self.assertNotIn('flower.mp4', r.content.decode())
        r = self.client.post(f'/api/cursos/lessons/{bloqueada.id}/complete/')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.alumno, leccion=bloqueada).exists())

    def test_completar_desbloquea_siguiente(self):
        self.login(self.alumno)
        primera, segunda = self.lecciones[0], self.lecciones[1]
        r = self.client.get(f'/api/cursos/lessons/{primera.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['video_url'])
        self.assertTrue(r.data['siguiente_bloqueada'])
        r = self.completar_api(primera)
        self.assertEqual(r.data['completada'], True)
        self.assertEqual(r.data['siguiente_id'], segunda.id)
        self.assertEqual(r.data['progreso_pct'], round(100 / 16))
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{segunda.id}/').status_code, 200)

    def test_listado_de_cursos(self):
        self.login(self.alumno)
        r = self.client.get('/api/cursos/courses/')
        self.assertEqual(len(r.data), 1)
        self.assertEqual(r.data[0]['lecciones_total'], 16)
        self.assertEqual(r.data[0]['estado_alumno'], 'en_curso')
        # No inscrito: no aparece
        otro = self.crear_usuario('otro', '9-9', ['cursos_alumno'])
        self.login(otro)
        self.assertEqual(self.client.get('/api/cursos/courses/').data, [])
        self.assertEqual(self.client.get(f'/api/cursos/courses/{self.curso.id}/').status_code, 404)


class VistaPreviaTests(CursosBase):
    def test_me_y_cambio_de_vista(self):
        self.login(self.profesor)
        r = self.client.get('/api/cursos/me/')
        self.assertEqual(r.data['roles'], ['alumno', 'profesor'])
        self.assertEqual(r.data['vista_activa'], 'alumno')
        self.assertEqual(r.data['rut'], '2-7')
        r = self.client.patch('/api/cursos/me/view/', {'vista': 'profesor'}, format='json')
        self.assertEqual(r.data['vista_activa'], 'profesor')
        self.assertEqual(self.client.patch('/api/cursos/me/view/', {'vista': 'admin'},
                                           format='json').status_code, 400)

    def test_en_vista_profesor_no_se_registra_avance_ni_intentos(self):
        self.login(self.profesor)
        self.client.patch('/api/cursos/me/view/', {'vista': 'profesor'}, format='json')
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertTrue(r.data['preview'])
        self.assertFalse(any(l['bloqueada'] for m in r.data['modulos'] for l in m['lecciones']))
        r = self.client.post(f'/api/cursos/lessons/{self.lecciones[5].id}/complete/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['preview'])
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.profesor).exists())

        r = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        self.assertTrue(r.data['preview'])
        self.assertIsNone(r.data['intento_id'])
        self.assertEqual(len(r.data['preguntas']), 36)
        self.assertFalse(Intento.objects.filter(usuario=self.profesor).exists())
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/')
        self.assertTrue(st.data['preview'])
        self.assertTrue(st.data['disponible'])

    def test_no_inscrito_profesor_ve_su_curso_en_preview(self):
        Inscripcion.objects.filter(usuario=self.profesor).delete()
        self.login(self.profesor)
        r = self.client.get('/api/cursos/courses/')
        self.assertEqual([c['id'] for c in r.data], [self.curso.id])
        self.assertTrue(r.data[0]['preview'])
        self.client.post(f'/api/cursos/lessons/{self.lecciones[0].id}/complete/')
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.profesor).exists())

    def test_profesor_inscrito_en_vista_alumno_sigue_en_preview(self):
        self.login(self.profesor)
        self.client.patch('/api/cursos/me/view/', {'vista': 'alumno'}, format='json')
        r = self.client.post(f'/api/cursos/lessons/{self.lecciones[0].id}/complete/')
        self.assertTrue(r.data['preview'])
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.profesor).exists())


class ExamenTests(CursosBase):
    def test_examen_bloqueado_hasta_completar_todas(self):
        self.login(self.alumno)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/')
        self.assertFalse(st.data['disponible'])
        self.assertTrue(st.data['motivo'])
        self.assertEqual(st.data['total_preguntas'], 36)
        self.assertEqual(st.data['correctas_requeridas'], 26)
        self.assertEqual(self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').status_code, 400)
        # 15 de 16 no alcanza
        for lec in self.lecciones[:15]:
            AvanceLeccion.objects.create(usuario=self.alumno, leccion=lec)
        self.assertEqual(self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').status_code, 400)
        self.assertFalse(Intento.objects.exists())
        AvanceLeccion.objects.create(usuario=self.alumno, leccion=self.lecciones[15])
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/')
        self.assertTrue(st.data['disponible'])
        self.assertEqual(self.client.get(f'/api/cursos/courses/{self.curso.id}/').data['estado_alumno'],
                         'examen_disponible')

    def test_26_de_36_aprueba(self):
        self.completar_todas(self.alumno)
        r = self.rendir(self.alumno, 26)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data['correctas'], r.data['total']), (26, 36))
        self.assertTrue(r.data['aprobado'])
        self.assertEqual(r.data['correctas_requeridas'], 26)
        self.assertEqual(r.data['porcentaje'], 72.22)
        self.assertIsNotNone(r.data['retroalimentacion'])
        self.assertEqual(len(r.data['retroalimentacion']), 36)
        self.assertEqual(self.client.get(f'/api/cursos/courses/{self.curso.id}/').data['estado_alumno'],
                         'aprobado')

    def test_25_de_36_reprueba_y_retro_solo_al_agotar_intentos(self):
        self.completar_todas(self.alumno)
        r = self.rendir(self.alumno, 25)
        self.assertFalse(r.data['aprobado'])
        self.assertEqual(r.data['intentos_restantes'], 1)
        self.assertIsNone(r.data['retroalimentacion'])  # aún queda un intento
        r2 = self.rendir(self.alumno, 25)
        self.assertEqual(r2.data['intentos_restantes'], 0)
        self.assertIsNotNone(r2.data['retroalimentacion'])
        self.assertEqual(self.client.get(f'/api/cursos/courses/{self.curso.id}/').data['estado_alumno'],
                         'reprobado')

    def test_intentos_extra_y_agotados(self):
        self.completar_todas(self.alumno)
        self.rendir(self.alumno, 0)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertEqual((st['intentos_max'], st['intentos_usados'], st['intentos_restantes']), (2, 1, 1))
        self.rendir(self.alumno, 0)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertEqual(st['intentos_restantes'], 0)
        self.assertFalse(st['disponible'])
        self.assertEqual(self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').status_code, 400)
        # Admin otorga un intento extra
        self.login(self.admin)
        r = self.client.post('/api/cursos/admin/attempts/grant/',
                             {'usuario': self.alumno.id, 'evaluacion': self.ev.id, 'motivo': 'Falla de red'},
                             format='json')
        self.assertEqual(r.status_code, 201)
        self.login(self.alumno)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertEqual((st['intentos_extra'], st['intentos_restantes']), (1, 1))
        self.assertTrue(st['disponible'])
        r = self.rendir(self.alumno, 30)
        self.assertTrue(r.data['aprobado'])

    def test_intento_anulado_no_cuenta(self):
        self.completar_todas(self.alumno)
        r = self.rendir(self.alumno, 0)
        self.login(self.admin)
        v = self.client.post(f'/api/cursos/admin/attempts/{r.data["id"]}/void/', {'motivo': 'Error'},
                             format='json')
        self.assertEqual(v.status_code, 200)
        self.assertTrue(v.data['anulado'])
        self.assertEqual(self.client.post(f'/api/cursos/admin/attempts/{r.data["id"]}/void/',
                                          {}, format='json').status_code, 400)
        self.login(self.alumno)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertEqual((st['intentos_usados'], st['intentos_restantes']), (0, 2))
        self.assertEqual(st['intentos'], [])

    def test_aprobado_no_puede_volver_a_rendir(self):
        self.completar_todas(self.alumno)
        self.assertTrue(self.rendir(self.alumno, 36).data['aprobado'])
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertTrue(st['aprobado'])
        self.assertFalse(st['disponible'])
        self.assertEqual(st['mejor_porcentaje'], 100)
        self.assertEqual(self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').status_code, 400)

    def test_start_nunca_expone_es_correcta_y_retoma_intento(self):
        self.completar_todas(self.alumno)
        self.login(self.alumno)
        r1 = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        self.assertNotIn('es_correcta', r1.content.decode())
        self.assertNotIn('explicacion', r1.content.decode())
        self.assertEqual(len(r1.data['preguntas']), 36)
        self.assertTrue(all(len(p['alternativas']) >= 2 for p in r1.data['preguntas']))
        # Recargar: mismo intento, mismas preguntas en el mismo orden, sin consumir otro intento
        r2 = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        self.assertEqual(r1.data['intento_id'], r2.data['intento_id'])
        self.assertEqual([p['id'] for p in r1.data['preguntas']], [p['id'] for p in r2.data['preguntas']])
        self.assertEqual(Intento.objects.filter(usuario=self.alumno).count(), 1)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/').data
        self.assertEqual(st['intento_abierto_id'], r1.data['intento_id'])
        self.assertEqual(st['intentos_restantes'], 1)

    def test_doble_submit_rechazado(self):
        self.completar_todas(self.alumno)
        self.login(self.alumno)
        r = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        url = f'/api/cursos/attempts/{r.data["intento_id"]}/submit/'
        self.assertEqual(self.client.post(url, {'respuestas': {}}, format='json').status_code, 200)
        r2 = self.client.post(url, {'respuestas': {}}, format='json')
        self.assertEqual(r2.status_code, 400)
        self.assertIn('detail', r2.data)

    def test_submit_valida_alternativas_y_propiedad(self):
        self.completar_todas(self.alumno)
        self.login(self.alumno)
        r = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        url = f'/api/cursos/attempts/{r.data["intento_id"]}/submit/'
        ajena = Alternativa.objects.exclude(pregunta_id=r.data['preguntas'][0]['id']).first()
        malo = self.client.post(url, {'respuestas': {str(r.data['preguntas'][0]['id']): ajena.id}},
                                format='json')
        self.assertEqual(malo.status_code, 400)
        # Otro usuario no puede enviar ni ver el intento
        self.login(self.profesor)
        self.assertEqual(self.client.post(url, {'respuestas': {}}, format='json').status_code, 404)
        self.assertEqual(self.client.get(f'/api/cursos/attempts/{r.data["intento_id"]}/').status_code, 404)

    def test_correccion_ignora_lo_que_diga_el_cliente(self):
        self.completar_todas(self.alumno)
        self.login(self.alumno)
        r = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/')
        r_env = self.client.post(f'/api/cursos/attempts/{r.data["intento_id"]}/submit/',
                                 {'respuestas': {}, 'correctas': 36, 'aprobado': True}, format='json')
        self.assertEqual(r_env.data['correctas'], 0)
        self.assertFalse(r_env.data['aprobado'])

    def test_sin_mostrar_respuestas_no_hay_retro(self):
        Evaluacion.objects.filter(pk=self.ev.pk).update(mostrar_respuestas=False)
        self.completar_todas(self.alumno)
        self.assertIsNone(self.rendir(self.alumno, 36).data['retroalimentacion'])

    def test_get_intento_enviado(self):
        self.completar_todas(self.alumno)
        r = self.rendir(self.alumno, 36)
        g = self.client.get(f'/api/cursos/attempts/{r.data["id"]}/')
        self.assertEqual(g.status_code, 200)
        self.assertEqual(g.data['correctas'], 36)


class PermisosTests(CursosBase):
    def test_alumno_no_accede_a_gestion_ni_admin(self):
        self.login(self.alumno)
        self.assertEqual(self.client.get('/api/cursos/manage/courses/').status_code, 403)
        self.assertEqual(self.client.get('/api/cursos/admin/users/').status_code, 403)
        self.assertEqual(self.client.get('/api/cursos/admin/audit/').status_code, 403)

    def test_profesor_ajeno_recibe_403(self):
        self.login(self.otro_profesor)
        self.assertEqual(self.client.get('/api/cursos/manage/courses/').data, [])
        self.assertEqual(self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/').status_code, 403)
        self.assertEqual(self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/students/').status_code, 403)
        self.assertEqual(self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/export/').status_code, 403)
        modulo = self.curso.modulos.first()
        self.assertEqual(self.client.patch(f'/api/cursos/manage/modules/{modulo.id}/', {'titulo': 'x'},
                                           format='json').status_code, 403)
        r = self.client.post('/api/cursos/manage/modules/', {'curso': self.curso.id, 'titulo': 'Nuevo'},
                             format='json')
        self.assertEqual(r.status_code, 403)

    def test_profesor_propio_gestiona(self):
        self.login(self.profesor)
        r = self.client.get('/api/cursos/manage/courses/')
        self.assertEqual([c['id'] for c in r.data], [self.curso.id])
        self.assertEqual(r.data[0]['num_lecciones'], 16)
        self.assertEqual(r.data[0]['num_alumnos'], 3)
        d = self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/')
        self.assertEqual(len(d.data['modulos']), 6)
        self.assertEqual(len(d.data['modulos'][1]['lecciones']), 4)
        # profesores no es editable por un profesor
        self.client.patch(f'/api/cursos/manage/courses/{self.curso.id}/',
                          {'profesores': [self.otro_profesor.id]}, format='json')
        self.assertEqual(list(self.curso.profesores.values_list('id', flat=True)), [self.profesor.id])
        # pero sí por admin
        self.login(self.admin)
        r = self.client.patch(f'/api/cursos/manage/courses/{self.curso.id}/',
                              {'profesores': [self.otro_profesor.id]}, format='json')
        self.assertEqual(r.data['profesores'], [self.otro_profesor.id])

    def test_profesor_crea_curso_y_queda_asignado(self):
        self.login(self.otro_profesor)
        r = self.client.post('/api/cursos/manage/courses/', {'titulo': 'Nuevo curso'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data['estado'], 'borrador')
        self.assertEqual(r.data['profesores'], [self.otro_profesor.id])

    def test_crud_modulos_lecciones_y_reorder(self):
        self.login(self.profesor)
        m = self.client.post('/api/cursos/manage/modules/',
                             {'curso': self.curso.id, 'codigo': 'X', 'titulo': 'Extra'}, format='json')
        self.assertEqual(m.status_code, 201, m.data)
        self.assertEqual(m.data['orden'], 7)
        l1 = self.client.post('/api/cursos/manage/lessons/',
                              {'modulo': m.data['id'], 'titulo': 'A', 'tipo': 'video',
                               'video_url': 'https://example.com/a.mp4', 'duracion_min': 3}, format='json')
        l2 = self.client.post('/api/cursos/manage/lessons/',
                              {'modulo': m.data['id'], 'titulo': 'B', 'tipo': 'presentacion',
                               'archivo': SimpleUploadedFile('p.pdf', b'%PDF-1.4 x', 'application/pdf')},
                              format='multipart')
        self.assertEqual((l1.status_code, l2.status_code), (201, 201), (l1.data, l2.data))
        self.assertEqual((l1.data['orden'], l2.data['orden']), (1, 2))
        self.assertTrue(l2.data['archivo'].startswith('http'))
        r = self.client.post('/api/cursos/manage/lessons/reorder/',
                             {'ids': [l2.data['id'], l1.data['id']]}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Leccion.objects.get(pk=l2.data['id']).orden, 1)
        lst = self.client.get(f'/api/cursos/manage/lessons/?curso={self.curso.id}&modulo={m.data["id"]}')
        self.assertEqual(len(lst.data), 2)
        r = self.client.post('/api/cursos/manage/modules/reorder/',
                             {'ids': [m.data['id'], self.curso.modulos.first().id]}, format='json')
        self.assertEqual(r.status_code, 200)
        # profesor ajeno no puede reordenar
        self.login(self.otro_profesor)
        r = self.client.post('/api/cursos/manage/lessons/reorder/',
                             {'ids': [l2.data['id'], l1.data['id']]}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_solo_admin_elimina_cursos(self):
        self.login(self.profesor)
        self.assertEqual(self.client.delete(f'/api/cursos/manage/courses/{self.curso.id}/').status_code, 403)


class PreguntasTests(CursosBase):
    def test_crud_pregunta_con_alternativas_anidadas_y_auditoria(self):
        self.login(self.profesor)
        modulo = self.curso.modulos.get(orden=2)
        payload = {'curso': self.curso.id, 'modulo': modulo.id, 'tipo': 'multiple', 'enunciado': '¿Cuál?',
                   'alternativas': [{'texto': 'a', 'es_correcta': False}, {'texto': 'b', 'es_correcta': True}]}
        r = self.client.post('/api/cursos/manage/questions/', payload, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        pid = r.data['id']
        self.assertEqual(len(r.data['alternativas']), 2)
        # sin correcta -> 400
        malo = dict(payload, alternativas=[{'texto': 'a', 'es_correcta': False},
                                           {'texto': 'b', 'es_correcta': False}])
        self.assertEqual(self.client.post('/api/cursos/manage/questions/', malo, format='json').status_code, 400)
        # editar alternativas conservando una y agregando otra
        alts = r.data['alternativas']
        r = self.client.patch(f'/api/cursos/manage/questions/{pid}/', {
            'alternativas': [{'id': alts[1]['id'], 'texto': 'b2', 'es_correcta': True},
                             {'texto': 'c', 'es_correcta': False}]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(sorted(a['texto'] for a in r.data['alternativas']), ['b2', 'c'])
        d = self.client.post(f'/api/cursos/manage/questions/{pid}/duplicate/')
        self.assertEqual(d.status_code, 201)
        self.assertTrue(d.data['enunciado'].endswith('(copia)'))
        self.assertEqual(self.client.get(f'/api/cursos/manage/questions/?curso={self.curso.id}&modulo={modulo.id}'
                                         ).status_code, 200)
        self.assertEqual(self.client.delete(f'/api/cursos/manage/questions/{pid}/').status_code, 204)
        acciones = set(RegistroAuditoria.objects.values_list('accion', flat=True))
        self.assertTrue({'pregunta_creada', 'pregunta_editada', 'pregunta_duplicada',
                         'pregunta_eliminada'} <= acciones)

    def test_profesor_ajeno_no_crea_pregunta(self):
        self.login(self.otro_profesor)
        r = self.client.post('/api/cursos/manage/questions/', {
            'curso': self.curso.id, 'tipo': 'vf', 'enunciado': 'x',
            'alternativas': [{'texto': 'V', 'es_correcta': True}, {'texto': 'F', 'es_correcta': False}]},
            format='json')
        self.assertEqual(r.status_code, 403)

    def test_importar_csv_y_xlsx(self):
        self.login(self.profesor)
        csv_txt = ('enunciado,tipo,modulo_codigo,explicacion,correcta,A,B,C,D,E,F\n'
                   '¿Uno?,multiple,C,porque,B,x,y,z,,,\n'
                   'Esto es cierto,vf,,,A,,,,,,\n'
                   'Sin correcta,multiple,C,,Z,x,y,,,,\n'
                   ',multiple,,,A,x,y,,,,\n'
                   'Ambigua,multiple,A,,A,x,y,,,,\n')
        r = self.client.post('/api/cursos/manage/questions/import/', {
            'curso': self.curso.id, 'file': SimpleUploadedFile('q.csv', csv_txt.encode('utf-8'))},
            format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['creadas'], 2)
        self.assertEqual(sorted(e['fila'] for e in r.data['errores']), [4, 5, 6])
        vf = Pregunta.objects.get(enunciado='Esto es cierto')
        self.assertEqual(sorted(vf.alternativas.values_list('texto', flat=True)), ['Falso', 'Verdadero'])
        self.assertTrue(Pregunta.objects.get(enunciado='¿Uno?').alternativas.get(texto='y').es_correcta)

        wb = Workbook()
        ws = wb.active
        ws.append(['enunciado', 'tipo', 'modulo_codigo', 'explicacion', 'correcta', 'A', 'B', 'C', 'D'])
        ws.append(['Desde excel', 'multiple', 3, '', 'C', 'a', 'b', 'c', 'd'])
        buf = io.BytesIO()
        wb.save(buf)
        r = self.client.post('/api/cursos/manage/questions/import/', {
            'curso': self.curso.id, 'file': SimpleUploadedFile('q.xlsx', buf.getvalue())}, format='multipart')
        self.assertEqual((r.data['creadas'], r.data['errores']), (1, []))
        self.assertEqual(Pregunta.objects.get(enunciado='Desde excel').modulo.orden, 3)

    def test_evaluacion_crud_y_random(self):
        self.login(self.profesor)
        r = self.client.post('/api/cursos/manage/exams/', {
            'curso': self.curso.id, 'titulo': 'Parcial', 'nota_minima_pct': 60, 'intentos_max': 3,
            'preguntas': []}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        eid = r.data['id']
        mod2 = self.curso.modulos.get(orden=2)
        mod3 = self.curso.modulos.get(orden=3)
        r = self.client.post(f'/api/cursos/manage/exams/{eid}/random/',
                             {'por_modulo': {str(mod2.id): 3, str(mod3.id): 2}}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data['preguntas']), 5)
        r = self.client.post(f'/api/cursos/manage/exams/{eid}/random/',
                             {'por_modulo': {str(mod2.id): 99}}, format='json')
        self.assertEqual(r.status_code, 400)
        orden = list(reversed(Evaluacion.objects.get(pk=eid).preguntas.values_list('id', flat=True)))
        r = self.client.patch(f'/api/cursos/manage/exams/{eid}/', {'preguntas': orden}, format='json')
        self.assertEqual(r.data['preguntas'], orden)
        self.assertEqual(len(self.client.get(f'/api/cursos/manage/exams/?curso={self.curso.id}').data), 2)


class GestionAlumnosTests(CursosBase):
    def test_asistencia_students_stats_export(self):
        self.completar_todas(self.alumno)
        self.rendir(self.alumno, 30)
        insc = Inscripcion.objects.get(usuario=self.alumno, curso=self.curso)
        self.login(self.profesor)
        r = self.client.patch(f'/api/cursos/manage/enrollments/{insc.id}/',
                              {'asistio_presencial': True}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['asistio_presencial'])
        self.assertIsNotNone(r.data['fecha_asistencia'])
        self.assertTrue(RegistroAuditoria.objects.filter(accion='asistencia_actualizada').exists())

        r = self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/students/')
        self.assertEqual(r.status_code, 200)
        fila = next(f for f in r.data if f['usuario_id'] == self.alumno.id)
        self.assertEqual(fila['estado_alumno'], 'completado')
        self.assertEqual(fila['progreso_pct'], 100)
        self.assertTrue(fila['aprobado'])
        self.assertEqual(len(fila['intentos']), 1)

        r = self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/stats/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.data), 36)
        self.assertEqual(sum(p['respuestas'] for p in r.data), 36)
        self.assertEqual(sum(p['correctas'] for p in r.data), 30)

        r = self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/export/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('spreadsheetml', r['Content-Type'])
        ws = load_workbook(io.BytesIO(r.content)).active
        self.assertEqual(ws.max_row, 4)  # cabecera + 3 inscritos

    def test_inscribir_y_desinscribir(self):
        nuevo = self.crear_usuario('nuevo', '8-8', ['cursos_alumno'])
        self.login(self.profesor)
        r = self.client.post('/api/cursos/manage/enrollments/', {'curso': self.curso.id, 'usuario': nuevo.id},
                             format='json')
        self.assertEqual(r.status_code, 201, r.data)
        again = self.client.post('/api/cursos/manage/enrollments/',
                                 {'curso': self.curso.id, 'usuario': nuevo.id}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.client.delete(f'/api/cursos/manage/enrollments/{r.data["id"]}/').status_code, 204)

    def test_profesor_ajeno_no_modifica_asistencia(self):
        insc = Inscripcion.objects.get(usuario=self.alumno, curso=self.curso)
        self.login(self.otro_profesor)
        r = self.client.patch(f'/api/cursos/manage/enrollments/{insc.id}/', {'asistio_presencial': True},
                              format='json')
        self.assertEqual(r.status_code, 403)


class AdminTests(CursosBase):
    def test_usuarios_buscar_y_roles(self):
        self.login(self.admin)
        r = self.client.get('/api/cursos/admin/users/?search=1-9')
        self.assertEqual([u['id'] for u in r.data], [self.alumno.id])
        self.assertEqual(r.data[0]['roles'], ['alumno'])
        r = self.client.get('/api/cursos/admin/users/?rol=profesor')
        self.assertEqual({u['id'] for u in r.data}, {self.profesor.id, self.otro_profesor.id, self.admin.id})
        r = self.client.patch(f'/api/cursos/admin/users/{self.alumno.id}/',
                              {'roles': ['alumno', 'profesor'], 'is_active': False}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['roles'], ['alumno', 'profesor'])
        self.assertFalse(r.data['is_active'])
        self.assertEqual(self.client.patch(f'/api/cursos/admin/users/{self.admin.id}/', {'is_active': False},
                                           format='json').status_code, 400)
        self.assertEqual(self.client.patch(f'/api/cursos/admin/users/{self.alumno.id}/', {'roles': ['x']},
                                           format='json').status_code, 400)

    def test_superuser_cuenta_como_admin(self):
        su = User.objects.create_superuser('root', 'r@t.cl', 'x')
        UserProfile.objects.create(user=su, tenant=self.tenant, rut='0-0')
        self.assertIn('admin', roles_de(su))
        self.login(su)
        self.assertEqual(self.client.get('/api/cursos/admin/users/').status_code, 200)

    def test_inscripcion_masiva(self):
        a = self.crear_usuario('uno', '5-1', ['cursos_alumno'])
        b = self.crear_usuario('dos', '5-2', ['cursos_alumno'])
        UserProfile.objects.filter(user=b).update(cia='7')
        self.login(self.admin)
        r = self.client.post('/api/cursos/admin/enrollments/bulk/',
                             {'curso': self.curso.id, 'usuario_ids': [a.id, self.alumno.id]}, format='json')
        self.assertEqual((r.data['creadas'], r.data['existentes']), (1, 1))
        r = self.client.post('/api/cursos/admin/enrollments/bulk/',
                             {'curso': self.curso.id, 'cia': '7'}, format='json')
        self.assertEqual((r.data['creadas'], r.data['existentes']), (1, 0))
        r = self.client.post('/api/cursos/admin/enrollments/bulk/',
                             {'curso': self.curso.id, 'todos': True}, format='json')
        self.assertEqual(r.data['creadas'], 1)  # otro_profesor
        self.assertEqual(self.client.post('/api/cursos/admin/enrollments/bulk/',
                                          {'curso': self.curso.id}, format='json').status_code, 400)

    def test_intentos_reportes_y_auditoria(self):
        self.completar_todas(self.alumno)
        self.rendir(self.alumno, 30)
        self.login(self.admin)
        r = self.client.get(f'/api/cursos/admin/attempts/?curso={self.curso.id}&usuario={self.alumno.id}')
        self.assertEqual(len(r.data), 1)
        self.assertEqual(r.data[0]['usuario_nombre'], 'Alumno Prueba')
        self.assertFalse(r.data[0]['anulado'])
        r = self.client.get('/api/cursos/admin/reports/')
        c = r.data['cursos'][0]
        self.assertEqual((c['inscritos'], c['aprobados'], c['completados'], c['en_curso']), (3, 1, 0, 2))
        r = self.client.get('/api/cursos/admin/audit/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any(x['accion'] == 'intento_enviado' for x in r.data))
        self.assertEqual(IntentoExtra.objects.count(), 0)


HOY = lambda: timezone.localdate()  # noqa: E731


class PlazosTests(CursosBase):
    def vencer(self, user=None, dias=1):
        Inscripcion.objects.filter(usuario=user or self.alumno).update(
            fecha_limite=HOY() - timedelta(days=dias))

    def test_campos_de_plazo_y_fecha_efectiva(self):
        self.login(self.alumno)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertEqual(str(r.data['fecha_limite']), str(self.curso.fecha_fin))  # seed: hoy + 30
        self.assertEqual(r.data['dias_restantes'], 30)
        self.assertFalse(r.data['vencido'])
        # La fecha individual manda sobre la del curso.
        Inscripcion.objects.filter(usuario=self.alumno).update(fecha_limite=HOY() + timedelta(days=3))
        r = self.client.get('/api/cursos/courses/')
        self.assertEqual(r.data[0]['dias_restantes'], 3)
        # Sin plazo: nulos.
        Inscripcion.objects.filter(usuario=self.alumno).update(fecha_limite=None)
        Curso.objects.filter(pk=self.curso.pk).update(fecha_fin=None)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertIsNone(r.data['fecha_limite'])
        self.assertIsNone(r.data['dias_restantes'])
        self.assertFalse(r.data['vencido'])

    def test_vence_al_terminar_el_dia_limite(self):
        Inscripcion.objects.filter(usuario=self.alumno).update(fecha_limite=HOY())
        self.login(self.alumno)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertEqual(r.data['dias_restantes'], 0)
        self.assertFalse(r.data['vencido'])
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{self.lecciones[0].id}/').status_code, 200)

    def test_vencido_queda_bloqueado_en_todo(self):
        self.vencer()
        self.login(self.alumno)
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertTrue(r.data['vencido'])
        self.assertEqual(r.data['estado_alumno'], 'vencido')
        self.assertEqual(r.data['dias_restantes'], -1)
        self.assertEqual(self.client.get('/api/cursos/courses/').data[0]['estado_alumno'], 'vencido')
        lec = self.lecciones[0]
        self.ver_video(self.alumno, lec)
        for method, url, body in [
            ('get', f'/api/cursos/lessons/{lec.id}/', None),
            ('post', f'/api/cursos/lessons/{lec.id}/complete/', None),
            ('post', f'/api/cursos/lessons/{lec.id}/progress/', {'segundos': 1, 'duracion': 100}),
            ('post', f'/api/cursos/exams/{self.ev.id}/start/', None),
        ]:
            r = getattr(self.client, method)(url, body, format='json')
            self.assertEqual(r.status_code, 403, url)
            self.assertEqual(r.data['code'], 'plazo_vencido', url)
            self.assertTrue(r.data['detail'])
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/')
        self.assertEqual(st.status_code, 200)
        self.assertFalse(st.data['disponible'])
        self.assertIn('plazo', st.data['motivo'])
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.alumno).exists())

    def test_submit_de_intento_abierto_bloqueado_al_vencer(self):
        self.completar_todas(self.alumno)
        self.login(self.alumno)
        intento_id = self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').data['intento_id']
        self.vencer()
        r = self.client.post(f'/api/cursos/attempts/{intento_id}/submit/', {'respuestas': {}}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.data['code'], 'plazo_vencido')
        self.assertIsNone(Intento.objects.get(pk=intento_id).enviado_en)

    def test_aprobado_nunca_se_bloquea(self):
        self.completar_todas(self.alumno)
        self.assertTrue(self.rendir(self.alumno, 36).data['aprobado'])
        self.vencer()
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertFalse(r.data['vencido'])
        self.assertEqual(r.data['estado_alumno'], 'aprobado')
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{self.lecciones[0].id}/').status_code, 200)

    def test_extender_plazo_desbloquea_y_audita(self):
        self.vencer()
        insc = Inscripcion.objects.get(usuario=self.alumno)
        self.login(self.profesor)
        nueva = HOY() + timedelta(days=10)
        r = self.client.patch(f'/api/cursos/manage/enrollments/{insc.id}/',
                              {'fecha_limite': str(nueva)}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(str(r.data['fecha_limite']), str(nueva))
        self.assertTrue(RegistroAuditoria.objects.filter(accion='plazo_actualizado').exists())
        self.login(self.alumno)
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{self.lecciones[0].id}/').status_code, 200)
        self.assertFalse(self.client.get(f'/api/cursos/courses/{self.curso.id}/').data['vencido'])
        # null vuelve a la fecha del curso
        self.login(self.profesor)
        r = self.client.patch(f'/api/cursos/manage/enrollments/{insc.id}/', {'fecha_limite': None},
                              format='json')
        self.assertIsNone(r.data['fecha_limite'])

    def test_otro_profesor_no_extiende_plazo(self):
        insc = Inscripcion.objects.get(usuario=self.alumno)
        self.login(self.otro_profesor)
        r = self.client.patch(f'/api/cursos/manage/enrollments/{insc.id}/',
                              {'fecha_limite': str(HOY())}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_preview_ignora_plazos(self):
        Inscripcion.objects.all().update(fecha_limite=HOY() - timedelta(days=5))
        self.login(self.profesor)  # profesor del curso => preview aunque esté inscrito
        r = self.client.get(f'/api/cursos/courses/{self.curso.id}/')
        self.assertTrue(r.data['preview'])
        self.assertFalse(r.data['vencido'])
        self.assertNotEqual(r.data['estado_alumno'], 'vencido')
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{self.lecciones[3].id}/').status_code, 200)
        self.assertEqual(self.client.post(f'/api/cursos/lessons/{self.lecciones[3].id}/complete/').status_code, 200)
        self.assertEqual(self.client.post(f'/api/cursos/exams/{self.ev.id}/start/').status_code, 200)
        st = self.client.get(f'/api/cursos/exams/{self.ev.id}/status/')
        self.assertTrue(st.data['disponible'])

    def test_gestion_students_reportes_y_curso(self):
        self.vencer()
        self.login(self.profesor)
        fila = next(f for f in self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/students/').data
                    if f['usuario_id'] == self.alumno.id)
        self.assertTrue(fila['vencido'])
        self.assertEqual(fila['dias_restantes'], -1)
        self.assertEqual(fila['estado_alumno'], 'vencido')
        self.assertEqual(str(fila['fecha_limite']), str(HOY() - timedelta(days=1)))
        self.login(self.admin)
        reporte = self.client.get('/api/cursos/admin/reports/').data['cursos'][0]
        self.assertEqual(reporte['vencidos'], 1)
        r = self.client.get(f'/api/cursos/manage/courses/{self.curso.id}/')
        self.assertEqual(r.data['dias_recordatorio'], [7, 3, 1, 0])
        self.assertEqual(r.data['fecha_fin'], str(self.curso.fecha_fin))

    def test_editar_fecha_fin_y_dias_recordatorio(self):
        self.login(self.profesor)
        url = f'/api/cursos/manage/courses/{self.curso.id}/'
        r = self.client.patch(url, {'fecha_fin': '2030-01-31', 'dias_recordatorio': [1, 5, 5, 0]},
                              format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['fecha_fin'], '2030-01-31')
        self.assertEqual(r.data['dias_recordatorio'], [5, 1, 0])
        for malo in ([61], [-1], ['a'], 'x', [1.5]):
            self.assertEqual(self.client.patch(url, {'dias_recordatorio': malo}, format='json').status_code,
                             400, malo)
        self.assertEqual(self.client.patch(url, {'fecha_fin': None}, format='json').status_code, 200)


class VideoProgresoTests(CursosBase):
    def setUp(self):
        super().setUp()
        self.lec = self.lecciones[0]
        self.url = f'/api/cursos/lessons/{self.lec.id}/progress/'
        self.login(self.alumno)

    def progreso(self, seg, dur=100):
        return self.client.post(self.url, {'segundos': seg, 'duracion': dur}, format='json')

    def pv(self):
        return ProgresoVideo.objects.get(usuario=self.alumno, leccion=self.lec)

    def test_detalle_de_leccion_expone_control_y_segundos(self):
        r = self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        self.assertTrue(r.data['controla_avance'])
        self.assertEqual(r.data['segundos_vistos'], 0)
        ProgresoVideo.objects.filter(usuario=self.alumno).update(segundos_max=42)
        self.assertEqual(self.client.get(f'/api/cursos/lessons/{self.lec.id}/').data['segundos_vistos'], 42)

    def test_preview_no_controla_ni_escribe(self):
        self.login(self.profesor)
        r = self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        self.assertFalse(r.data['controla_avance'])
        self.assertEqual(r.data['segundos_vistos'], 0)
        r = self.progreso(50)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(ProgresoVideo.objects.filter(usuario=self.profesor).exists())

    def test_rechaza_saltos_mayores_a_la_tolerancia(self):
        self.client.get(f'/api/cursos/lessons/{self.lec.id}/')  # abre el video: empieza a correr el tiempo
        r = self.progreso(60)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['segundos_max'], 0)  # 0 + ~0 s reales + 5 s de tolerancia
        self.assertEqual(self.pv().segundos_max, 0)
        r = self.progreso(5)
        self.assertEqual(r.data['segundos_max'], 5)

    def test_acepta_tiempo_real_transcurrido_y_no_retrocede(self):
        self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        ahora = timezone.now()
        with mock.patch('django.utils.timezone.now', return_value=ahora + timedelta(seconds=30)):
            r = self.progreso(33)  # 30 s reales + 5 s de tolerancia
            self.assertEqual(r.data['segundos_max'], 33)
        with mock.patch('django.utils.timezone.now', return_value=ahora + timedelta(seconds=40)):
            r = self.progreso(10)  # retroceder está permitido pero el máximo se conserva
            self.assertEqual(r.data['segundos_max'], 33)

    def test_la_tolerancia_no_se_acumula_con_llamadas_frecuentes(self):
        self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        ahora = timezone.now()
        pos = 0
        for t in range(1, 11):  # una llamada por segundo pidiendo siempre el máximo permitido
            with mock.patch('django.utils.timezone.now', return_value=ahora + timedelta(seconds=t)):
                pos = self.progreso(pos + 6).data['segundos_max'] or pos
        self.assertLessEqual(self.pv().segundos_max, 10 + 5 + 1)

    def test_validacion_de_entrada(self):
        for body in ({'segundos': 'x', 'duracion': 10}, {'segundos': -1, 'duracion': 10},
                     {'duracion': 10}):
            self.assertEqual(self.client.post(self.url, body, format='json').status_code, 400)

    def test_complete_exige_90_por_ciento(self):
        complete = f'/api/cursos/lessons/{self.lec.id}/complete/'
        self.assertEqual(self.client.post(complete).status_code, 400)  # sin progreso
        self.ver_video(self.alumno, self.lec, pct=0.89)
        r = self.client.post(complete)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(AvanceLeccion.objects.filter(usuario=self.alumno).exists())
        self.ver_video(self.alumno, self.lec, pct=0.9)
        self.assertEqual(self.client.post(complete).status_code, 200)
        self.assertTrue(AvanceLeccion.objects.filter(usuario=self.alumno, leccion=self.lec).exists())

    def test_flujo_completo_por_api(self):
        self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        ahora = timezone.now()
        pos = 0
        for t in range(0, 100, 5):
            with mock.patch('django.utils.timezone.now', return_value=ahora + timedelta(seconds=t + 5)):
                pos = self.progreso(t + 5).data['segundos_max']
        self.assertEqual(pos, 100)
        self.assertEqual(self.client.post(f'/api/cursos/lessons/{self.lec.id}/complete/').status_code, 200)

    def test_pdf_y_otros_proveedores_siguen_con_boton_manual(self):
        Leccion.objects.filter(pk=self.lec.pk).update(tipo='presentacion', video_url='')
        r = self.client.get(f'/api/cursos/lessons/{self.lec.id}/')
        self.assertFalse(r.data['controla_avance'])
        self.assertEqual(self.client.post(f'/api/cursos/lessons/{self.lec.id}/complete/').status_code, 200)
        otra = self.lecciones[1]
        Leccion.objects.filter(pk=otra.pk).update(video_url='https://www.youtube.com/watch?v=abc')
        self.assertFalse(self.client.get(f'/api/cursos/lessons/{otra.id}/').data['controla_avance'])
        self.assertEqual(self.client.post(f'/api/cursos/lessons/{otra.id}/complete/').status_code, 200)

    def test_vimeo_y_formatos_de_archivo_controlan_avance(self):
        for url in ('https://vimeo.com/123456', 'https://player.vimeo.com/video/1',
                    'https://x.cl/v.WEBM', 'https://x.cl/v.ogg?token=1', 'https://x.cl/v.m4v'):
            Leccion.objects.filter(pk=self.lec.pk).update(video_url=url)
            self.assertTrue(self.client.get(f'/api/cursos/lessons/{self.lec.id}/').data['controla_avance'], url)


class RecordatoriosTests(CursosBase):
    def correr(self, *args):
        call_command('enviar_recordatorios_cursos', *args, stdout=io.StringIO(), stderr=io.StringIO())

    def poner_plazo(self, dias, user=None):
        Inscripcion.objects.filter(usuario=user or self.alumno).update(
            fecha_limite=HOY() + timedelta(days=dias))

    def setUp(self):
        super().setUp()
        # Solo el alumno tiene plazo: el curso y el resto de inscritos quedan sin fecha.
        Curso.objects.filter(pk=self.curso.pk).update(fecha_fin=None)
        mail.outbox = []

    def test_envia_en_dias_configurados_y_no_duplica(self):
        self.poner_plazo(3)
        self.correr()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['alumno@test.cl'])
        self.assertIn('Programa CALMA', mail.outbox[0].subject)
        self.assertIn(f'/cursos/{self.curso.id}', mail.outbox[0].alternatives[0][0])
        self.correr()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(RecordatorioEnviado.objects.count(), 1)

    def test_dias_fuera_de_la_lista_no_envian(self):
        self.poner_plazo(5)
        self.correr()
        self.assertEqual(len(mail.outbox), 0)
        for dias in (7, 1, 0):
            self.poner_plazo(dias)
            self.correr()
        self.assertEqual(len(mail.outbox), 3)

    def test_respeta_dias_recordatorio_del_curso(self):
        Curso.objects.filter(pk=self.curso.pk).update(dias_recordatorio=[5])
        self.poner_plazo(5)
        self.correr()
        self.assertEqual(len(mail.outbox), 1)
        self.poner_plazo(3)
        self.correr()
        self.assertEqual(len(mail.outbox), 1)

    def test_usa_fecha_fin_del_curso_si_no_hay_individual(self):
        Curso.objects.filter(pk=self.curso.pk).update(fecha_fin=HOY() + timedelta(days=1))
        self.correr()
        # alumno, profesor y admin están inscritos y no aprobaron
        self.assertEqual(sorted(m.to[0] for m in mail.outbox),
                         ['admin@test.cl', 'alumno@test.cl', 'profesor@test.cl'])

    def test_no_envia_a_aprobados_vencidos_ni_sin_correo(self):
        self.completar_todas(self.alumno)
        self.rendir(self.alumno, 36)
        self.poner_plazo(3)
        self.correr()
        self.assertEqual(len(mail.outbox), 0)
        sin_correo = self.crear_usuario('sincorreo', '8-8', ['cursos_alumno'])
        sin_correo.email = ''
        sin_correo.save()
        Inscripcion.objects.create(usuario=sin_correo, curso=self.curso, fecha_limite=HOY() + timedelta(days=1))
        Inscripcion.objects.filter(usuario=self.profesor).update(fecha_limite=HOY() - timedelta(days=1))
        self.correr()
        self.assertEqual(len(mail.outbox), 0)

    def test_extender_plazo_vuelve_a_disparar(self):
        self.poner_plazo(1)
        self.correr()
        self.assertEqual(len(mail.outbox), 1)
        self.poner_plazo(3)  # profesor extiende el plazo
        self.correr()
        self.assertEqual(len(mail.outbox), 2)
        self.correr()
        self.assertEqual(len(mail.outbox), 2)

    def test_dry_run_no_envia_ni_registra(self):
        self.poner_plazo(3)
        self.correr('--dry-run')
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(RecordatorioEnviado.objects.count(), 0)

    def test_con_backend_asincrono_usa_smtp_sincrono(self):
        from cursos.management.commands.enviar_recordatorios_cursos import Command
        with override_settings(EMAIL_BACKEND='bomberos.email_backend.AsyncSingletonEmailBackend'):
            with mock.patch('cursos.management.commands.enviar_recordatorios_cursos.get_connection') as gc:
                Command()._conexion()
        gc.assert_called_once_with('django.core.mail.backends.smtp.EmailBackend')


class MensajesTests(CursosBase):
    def setUp(self):
        super().setUp()
        self.a2 = self.crear_usuario('ana', '5-5', ['cursos_alumno'])
        self.a3 = self.crear_usuario('beto', '6-6', ['cursos_alumno'])
        self.a4 = self.crear_usuario('cami', '7-7', ['cursos_alumno'])
        for u in (self.a2, self.a3, self.a4):
            Inscripcion.objects.create(usuario=u, curso=self.curso)
        # a2: aprobada; a3: con lecciones completas (sin examen); a4: plazo vencido
        self.completar_todas(self.a2)
        self.rendir(self.a2, 36)
        self.completar_todas(self.a3)
        Inscripcion.objects.filter(usuario=self.a4).update(fecha_limite=HOY() - timedelta(days=2))
        mail.outbox = []
        self.url = f'/api/cursos/manage/courses/{self.curso.id}/messages/'

    def destinatarios(self, filtro):
        self.login(self.profesor)
        r = self.client.get(self.url + 'recipients/', {'filtro': filtro})
        self.assertEqual(r.status_code, 200)
        return r.data

    def test_recipients_por_filtro(self):
        # alumno (en curso), ana (aprobada), beto, cami (vencida); el profesor del curso se excluye.
        # El admin está inscrito y cuenta como alumno.
        self.assertEqual(self.destinatarios('todos')['total'], 5)
        self.assertEqual(self.destinatarios('no_aprobados')['total'], 4)
        self.assertEqual(self.destinatarios('sin_terminar')['total'], 3)
        self.assertEqual(self.destinatarios('vencidos')['total'], 1)
        self.login(self.profesor)
        self.assertEqual(self.client.get(self.url + 'recipients/', {'filtro': 'xx'}).status_code, 400)

    def test_envia_un_correo_por_alumno_sin_copias(self):
        self.login(self.profesor)
        r = self.client.post(self.url, {'asunto': 'Ojo', 'cuerpo': 'Hola a todos\nsaludos',
                                        'filtro': 'no_aprobados'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['enviados'], r.data['sin_correo']), (4, 0))
        self.assertEqual(len(mail.outbox), 4)
        self.assertTrue(all(len(m.to) == 1 and not m.cc and not m.bcc for m in mail.outbox))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox),
                         ['admin@test.cl', 'alumno@test.cl', 'beto@test.cl', 'cami@test.cl'])
        self.assertIn('Ojo', mail.outbox[0].subject)
        self.assertIn('Hola a todos', mail.outbox[0].alternatives[0][0])
        msg = MensajeCurso.objects.get(pk=r.data['id'])
        self.assertEqual((msg.enviados, msg.filtro, msg.autor), (4, 'no_aprobados', self.profesor))
        self.assertTrue(RegistroAuditoria.objects.filter(accion='mensaje_enviado').exists())

    def test_usuarios_sin_correo_se_cuentan_y_no_se_envian(self):
        User.objects.filter(pk=self.a3.pk).update(email='')
        self.assertEqual(self.destinatarios('todos'), {'total': 5, 'con_correo': 4, 'sin_correo': 1})
        r = self.client.post(self.url, {'asunto': 'A', 'cuerpo': 'B', 'filtro': 'todos'}, format='json')
        self.assertEqual((r.data['enviados'], r.data['sin_correo']), (4, 1))
        self.assertEqual(len(mail.outbox), 4)
        # el aviso igual aparece dentro del curso para quien no tiene correo
        self.login(self.a3)
        self.assertEqual(len(self.client.get(f'/api/cursos/courses/{self.curso.id}/messages/').data), 1)

    def test_historial_para_profesor(self):
        self.login(self.profesor)
        self.client.post(self.url, {'asunto': 'Uno', 'cuerpo': 'x', 'filtro': 'todos'}, format='json')
        self.client.post(self.url, {'asunto': 'Dos', 'cuerpo': 'y', 'filtro': 'vencidos'}, format='json')
        r = self.client.get(self.url)
        self.assertEqual([m['asunto'] for m in r.data], ['Dos', 'Uno'])
        self.assertEqual(set(r.data[0]), {'id', 'asunto', 'cuerpo', 'filtro', 'autor_nombre', 'enviados', 'fecha'})
        self.assertEqual(r.data[0]['filtro'], 'vencidos')
        self.assertEqual(r.data[0]['enviados'], 1)

    def test_validacion_del_mensaje(self):
        self.login(self.profesor)
        for body in ({'asunto': '', 'cuerpo': 'x'}, {'asunto': 'a', 'cuerpo': ''},
                     {'asunto': 'a', 'cuerpo': 'x', 'filtro': 'nadie'}):
            self.assertEqual(self.client.post(self.url, body, format='json').status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_profesor_de_otro_curso_recibe_403(self):
        self.login(self.otro_profesor)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.url + 'recipients/').status_code, 403)
        r = self.client.post(self.url, {'asunto': 'a', 'cuerpo': 'b', 'filtro': 'todos'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)
        self.login(self.alumno)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_admin_puede_enviar(self):
        self.login(self.admin)
        r = self.client.post(self.url, {'asunto': 'a', 'cuerpo': 'b', 'filtro': 'vencidos'}, format='json')
        self.assertEqual((r.status_code, r.data['enviados']), (201, 1))

    def test_alumno_solo_ve_avisos_que_le_correspondian(self):
        self.login(self.profesor)
        self.client.post(self.url, {'asunto': 'Para todos', 'cuerpo': 'x', 'filtro': 'todos'}, format='json')
        self.client.post(self.url, {'asunto': 'Solo no aprobados', 'cuerpo': 'y',
                                    'filtro': 'no_aprobados'}, format='json')
        url = f'/api/cursos/courses/{self.curso.id}/messages/'
        self.login(self.a2)  # aprobada: no era destinataria del segundo
        r = self.client.get(url)
        self.assertEqual([m['asunto'] for m in r.data], ['Para todos'])
        self.assertEqual(set(r.data[0]), {'id', 'asunto', 'cuerpo', 'autor_nombre', 'fecha'})
        self.login(self.alumno)
        self.assertEqual([m['asunto'] for m in self.client.get(url).data],
                         ['Solo no aprobados', 'Para todos'])
        # no inscrito: el curso no es visible
        self.login(self.crear_usuario('otro', '9-9', ['cursos_alumno']))
        self.assertEqual(self.client.get(url).status_code, 404)


class DestinatariosActivosTests(CursosBase):
    def test_destinatarios_por_filtro_excluye_inactivos(self):
        from cursos import services
        User.objects.filter(pk=self.alumno.pk).update(is_active=False)
        ids = [i.usuario_id for i in services.destinatarios_por_filtro(self.curso, 'todos')]
        self.assertNotIn(self.alumno.pk, ids)
        self.assertIn(self.admin.pk, ids)
