from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from bomberos.models import Modulo, Tenant, TenantModulo, UserProfile
from cursos.models import (
    Alternativa, Curso, CursoModulo, Evaluacion, EvaluacionPregunta, Inscripcion, Leccion, Pregunta,
)
from cursos.permissions import GRUPOS

VIDEO_PLACEHOLDER = 'https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4'
PASSWORD_DEMO = 'cursos1234'

# (codigo, titulo, [(titulo lección, duración)]). La primera lección de cada módulo 1-5 es su presentación.
MODULOS = [
    ('0', 'Introducción al Programa CALMA', [('00 Introducción', 5)]),
    ('C', 'Comprende qué está pasando', [
        ('Presentación del módulo C', 2),
        ('01 Lo que viviste no es solo estrés', 9),
        ('02 El mismo llamado, distintas personas', 10),
        ('03 Por qué te acordaste de eso hoy', 11)]),
    ('A', 'Acompaña, no resuelvas', [
        ('Presentación del módulo A', 2),
        ('04 Qué hacer cuando alguien se quiebra', 10),
        ('05 Lo que nunca hay que decir', 9)]),
    ('L', 'Lee las señales antes de que sea tarde', [
        ('Presentación del módulo L', 2),
        ('06 Las señales que no se dicen', 11),
        ('07 Cómo acercarse sin invadir', 10)]),
    ('M', 'Mírate justo después del incidente', [
        ('Presentación del módulo M', 2),
        ('08 Por qué no puedes irte solo a tu casa', 9),
        ('09 El defusing', 11)]),
    ('A', 'Activa la red de apoyo', [
        ('Presentación del módulo A', 2),
        ('10 Quién sostiene esto en tu compañía', 10)]),
]

# Preguntas placeholder por módulo (módulos 1 a 5): 8 + 7 + 7 + 7 + 7 = 36.
PREGUNTAS_POR_MODULO = [8, 7, 7, 7, 7]

# RUT, nombres, apellidos, email, grupos, es_superuser
USUARIOS_DEMO = [
    ('11111111-1', 'Matías', 'Soto', 'Rojas', 'demo_alumno', ['alumno']),
    ('22222222-2', 'Camila', 'Fuentes', 'Araya', 'demo_profesor', ['alumno', 'profesor']),
    ('33333333-3', 'Rodrigo', 'Valenzuela', 'Pizarro', 'demo_admin', ['alumno', 'profesor', 'admin']),
]


class Command(BaseCommand):
    help = 'Crea (de forma idempotente) el módulo, grupos y el curso CALMA con su examen.'

    def add_arguments(self, parser):
        parser.add_argument('--demo-users', action='store_true',
                            help='Crea usuarios demo (alumno, profesor, admin). Solo para local.')

    @transaction.atomic
    def handle(self, *args, **opts):
        self._modulo_por_tenant()
        for nombre in GRUPOS.values():
            Group.objects.get_or_create(name=nombre)
        curso = self._curso()
        self._evaluacion(curso)
        if opts['demo_users']:
            self._usuarios_demo(curso)
        if opts['verbosity']:
            self.stdout.write(self.style.SUCCESS('Seed CALMA listo.'))

    def _modulo_por_tenant(self):
        modulo, _ = Modulo.objects.get_or_create(
            clave='cursos', defaults={'nombre': 'Cursos', 'descripcion': 'Plataforma de cursos (LMS).'})
        if not Tenant.objects.exists():
            Tenant.objects.create(nombre='Tercera Compañía', subdominio='tercera')
        for tenant in Tenant.objects.all():
            TenantModulo.objects.get_or_create(tenant=tenant, modulo=modulo, defaults={'is_active': True})

    def _curso(self):
        curso, _ = Curso.objects.get_or_create(
            titulo='Programa CALMA',
            defaults={
                'descripcion': 'Curso online de salud mental para bomberos: 16 cápsulas, examen final '
                               'y encuentro presencial en el cuartel.',
                'estado': 'publicado',
            })
        if curso.fecha_fin is None:
            curso.fecha_fin = timezone.localdate() + timedelta(days=30)
            curso.save(update_fields=['fecha_fin'])
        for orden, (codigo, titulo, lecciones) in enumerate(MODULOS, start=1):
            modulo, _ = CursoModulo.objects.get_or_create(
                curso=curso, orden=orden, defaults={'codigo': codigo, 'titulo': titulo})
            for n, (ltitulo, dur) in enumerate(lecciones, start=1):
                Leccion.objects.get_or_create(
                    modulo=modulo, orden=n,
                    defaults={'titulo': ltitulo, 'tipo': 'video', 'video_url': VIDEO_PLACEHOLDER,
                              'duracion_min': dur, 'publicada': True})
        return curso

    def _evaluacion(self, curso):
        ev, _ = Evaluacion.objects.get_or_create(
            curso=curso, titulo='Examen final CALMA',
            defaults={'nota_minima_pct': 70, 'intentos_max': 2, 'mostrar_respuestas': True})
        modulos = [m for m in CursoModulo.objects.filter(curso=curso).order_by('orden') if m.orden >= 2]
        orden = 0
        for modulo, cantidad in zip(modulos, PREGUNTAS_POR_MODULO):
            for n in range(1, cantidad + 1):
                orden += 1
                es_vf = n % 4 == 0
                enunciado = f'[Placeholder] Módulo {modulo.codigo} ({modulo.titulo}) - pregunta {n}'
                pregunta, creada = Pregunta.objects.get_or_create(
                    curso=curso, enunciado=enunciado,
                    defaults={'modulo': modulo, 'tipo': 'vf' if es_vf else 'multiple',
                              'explicacion': 'Explicación de ejemplo: reemplazar por la retroalimentación real.'})
                if creada:
                    if es_vf:
                        opciones = [('Verdadero', n % 8 == 0), ('Falso', n % 8 != 0)]
                    else:
                        correcta = (orden - 1) % 4
                        opciones = [(f'Alternativa {chr(65 + i)} de ejemplo', i == correcta) for i in range(4)]
                    for i, (texto, ok) in enumerate(opciones):
                        Alternativa.objects.create(pregunta=pregunta, texto=texto, es_correcta=ok, orden=i)
                EvaluacionPregunta.objects.get_or_create(evaluacion=ev, pregunta=pregunta,
                                                         defaults={'orden': orden})

    def _usuarios_demo(self, curso):
        tenant = Tenant.objects.order_by('id').first()
        for rut, nombres, ap_p, ap_m, username, roles in USUARIOS_DEMO:
            user, creado = User.objects.get_or_create(
                username=username, defaults={'email': f'{username}@demo.local', 'first_name': nombres,
                                             'last_name': ap_p})
            if creado:
                user.set_password(PASSWORD_DEMO)
                user.save()
            UserProfile.objects.get_or_create(
                user=user,
                defaults={'tenant': tenant, 'rut': rut, 'nombres': nombres, 'apellido_paterno': ap_p,
                          'apellido_materno': ap_m, 'cia': '3'})
            for rol in roles:
                user.groups.add(Group.objects.get(name=GRUPOS[rol]))
            Inscripcion.objects.get_or_create(usuario=user, curso=curso)
            if 'profesor' in roles:
                curso.profesores.add(user)
