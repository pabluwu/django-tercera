from django.conf import settings
from django.core.mail import get_connection
from django.core.management.base import BaseCommand
from django.db import IntegrityError
from django.utils import timezone

from bomberos.utils import send_email_notification
from cursos import services
from cursos.models import Inscripcion, RecordatorioEnviado

SMTP = 'django.core.mail.backends.smtp.EmailBackend'


class Command(BaseCommand):
    help = ('Envía recordatorios de plazo a los alumnos no aprobados según Curso.dias_recordatorio. '
            'Es idempotente (RecordatorioEnviado) y envía de forma síncrona.')

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Solo muestra lo que se enviaría.')

    def _conexion(self):
        # El backend asíncrono usa un hilo daemon: el proceso podría terminar antes de enviar.
        if settings.EMAIL_BACKEND.endswith('AsyncSingletonEmailBackend'):
            return get_connection(SMTP)
        return get_connection()  # console / locmem / smtp configurado

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        hoy = timezone.localdate()
        conexion = self._conexion()
        enviados = omitidos = 0
        inscripciones = (
            Inscripcion.objects.filter(curso__estado='publicado', usuario__is_active=True)
            .select_related('usuario__bombero', 'curso').order_by('id')
        )
        for insc in inscripciones:
            curso, user = insc.curso, insc.usuario
            limite = services.fecha_limite_efectiva(insc)
            if not limite:
                continue
            dias = (limite - hoy).days
            if dias < 0 or dias not in (curso.dias_recordatorio or []):
                continue
            if services.aprobo_curso(user, curso):
                continue
            if RecordatorioEnviado.objects.filter(inscripcion=insc, fecha_limite=limite, dias=dias).exists():
                continue
            email = (user.email or '').strip()
            if not email:
                omitidos += 1
                continue
            if dry:
                self.stdout.write(f'[dry-run] {email}: {curso.titulo} vence {limite} (en {dias} d)')
                enviados += 1
                continue
            _h, _t, pct = services.progreso(services.estado_lecciones(user, curso, False))
            ok = send_email_notification(
                f'Recordatorio: el curso {curso.titulo} vence '
                + ('hoy' if dias == 0 else f'en {dias} día' + ('s' if dias != 1 else '')),
                'emails/curso_recordatorio.html',
                {'nombre': services.nombre_de(user), 'curso': curso, 'dias': dias,
                 'fecha_limite': limite, 'progreso_pct': pct, 'url_curso': services.url_curso(curso)},
                [email], connection=conexion)
            if not ok:
                self.stderr.write(f'No se pudo enviar a {email} ({curso.titulo}); se reintentará.')
                continue
            try:
                RecordatorioEnviado.objects.create(inscripcion=insc, fecha_limite=limite, dias=dias)
            except IntegrityError:
                pass
            enviados += 1
        verbo = 'por enviar' if dry else 'enviados'
        self.stdout.write(f'Recordatorios {verbo}: {enviados}; sin correo: {omitidos}.')
