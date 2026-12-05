import logging
from datetime import timedelta
from uuid import uuid4
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.timezone import localtime, now
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)

def send_email_notification(subject, template_name, context, recipients, text_body=None, attachments=None,
                            connection=None):
    """
    Función genérica para enviar correos electrónicos con contenido HTML y adjuntos opcionales.
    """
    if not recipients:
        logger.warning(f"No hay destinatarios para el correo: {subject}")
        return False

    # Nunca se notifica a usuarios desactivados
    inactivos = set(
        get_user_model().objects.filter(email__in=recipients, is_active=False)
        .values_list('email', flat=True)
    )
    if inactivos:
        logger.info(f"Se omiten {len(inactivos)} destinatario(s) inactivo(s) en el correo: {subject}")
        recipients = [r for r in recipients if r not in inactivos]
        if not recipients:
            logger.warning(f"Todos los destinatarios están inactivos para el correo: {subject}")
            return False

    try:
        html_body = render_to_string(template_name, context)
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=text_body or subject,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            connection=connection,
        )
        email.attach_alternative(html_body, "text/html")

        if attachments:
            for attachment in attachments:
                email.attach(**attachment)

        email.send(fail_silently=False)
        return True
    except Exception:
        logger.exception(f"Error enviando correo: {subject}")
        return False

def send_licencia_confirmation_email(licencia):
    """
    Envía un correo de confirmación al autor de la licencia.
    """
    user = licencia.autor
    if not user.is_active:
        logger.info(f"El usuario {user.username} está inactivo; no se envía el correo.")
        return False
    if not user.email:
        logger.warning(f"El usuario {user.username} no tiene email registrado.")
        return False

    citacion = licencia.citacion
    context = {
        'user': user,
        'licencia': licencia,
        'citacion': citacion,
    }

    subject = f"Confirmación de Licencia - {citacion.nombre}"
    template = 'emails/licencia_created.html'
    
    fecha_local = localtime(citacion.fecha) if citacion.fecha else None
    text_body = (
        f"Hola {user.first_name}, se ha registrado tu licencia correctamente.\n\n"
        f"Motivo: {licencia.motivo}\n"
        f"Citación: {citacion.nombre}\n"
        f"Fecha Citación: {fecha_local.strftime('%d/%m/%Y %H:%M') if fecha_local else 'N/A'}\n"
    )

    return send_email_notification(subject, template, context, [user.email], text_body)

def send_licencia_status_email(licencia):
    """
    Envía una notificación al solicitante indicando si su licencia fue aceptada o rechazada.
    """
    user = licencia.autor
    if not user.is_active:
        logger.info(f"El usuario {user.username} está inactivo; no se envía el correo.")
        return False
    if not user.email:
        logger.warning(f"El usuario {user.username} no tiene email registrado.")
        return False

    citacion = licencia.citacion
    context = {
        'user': user,
        'licencia': licencia,
        'citacion': citacion,
    }

    estado_str = licencia.get_estado_display()
    subject = f"Resultado de Licencia: {estado_str} - {citacion.nombre}"
    template = 'emails/licencia_resultado.html'

    fecha_local = localtime(citacion.fecha) if citacion.fecha else None
    text_body = (
        f"Hola {user.first_name}, tu solicitud de licencia ha sido {estado_str.lower()}.\n\n"
        f"Motivo: {licencia.motivo}\n"
        f"Citación: {citacion.nombre}\n"
        f"Fecha Citación: {fecha_local.strftime('%d/%m/%Y %H:%M') if fecha_local else 'N/A'}\n"
    )

    return send_email_notification(subject, template, context, [user.email], text_body)

def build_citacion_ics(citacion):
    """
    Construye el contenido de un archivo ICS para una citación.
    """
    if not citacion.fecha:
        return None

    dtstart = localtime(citacion.fecha)
    dtend = dtstart + timedelta(hours=1)
    dtstamp = localtime(now())
    uid = f"citacion-{citacion.id}-{uuid4()}@tercera-api"

    def format_dt(value):
        return value.strftime("%Y%m%dT%H%M%S")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Tercera API//Citaciones//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{format_dt(dtstamp)}",
        f"DTSTART:{format_dt(dtstart)}",
        f"DTEND:{format_dt(dtend)}",
        f"SUMMARY:{citacion.nombre}",
        f"DESCRIPTION:{citacion.descripcion or ''}",
        f"LOCATION:{citacion.lugar}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines)

def send_citacion_notification_email(citacion):
    """
    Envía una notificación de nueva citación a todos los usuarios activos que tengan email.
    """
    User = get_user_model()
    # Obtener todos los correos de usuarios activos que tengan email
    recipients = list(User.objects.filter(is_active=True).exclude(email__isnull=True).exclude(email='').values_list('email', flat=True))
    
    if not recipients:
        logger.warning("No hay usuarios activos con email para notificación de citaciones.")
        return False

    base_url = getattr(settings, 'FRONTEND_BASE_URL', 'http://localhost:3000').rstrip('/')
    citacion_url = f"{base_url}/citaciones/{citacion.id}"

    fecha_local = localtime(citacion.fecha) if citacion.fecha else None
    context = {
        'citacion': citacion,
        'fecha': fecha_local,
        'citacion_url': citacion_url,
    }

    subject = f"Nueva citación: {citacion.nombre}"
    text_body = (
        "Se ha creado una nueva citación.\n\n"
        f"Nombre: {citacion.nombre}\n"
        f"Descripción: {citacion.descripcion or '-'}\n"
        f"Fecha: {fecha_local.strftime('%d/%m/%Y %H:%M') if fecha_local else '-'}\n"
        f"Lugar: {citacion.lugar}\n"
        f"Tenida: {citacion.tenida}\n\n"
        f"Ver detalle: {citacion_url}\n"
    )

    attachments = []
    ics_content = build_citacion_ics(citacion)
    if ics_content:
        attachments.append({
            'filename': f"citacion-{citacion.id}.ics",
            'content': ics_content,
            'mimetype': "text/calendar; charset=utf-8",
        })

    return send_email_notification(
        subject, 
        'emails/citacion_created.html', 
        context, 
        recipients, 
        text_body, 
        attachments
    )

def send_comprobante_upload_notification(comprobante):
    """
    Notifica al bombero y a todos los Tesoreros que se ha subido un nuevo comprobante.
    """
    User = get_user_model()
    bombero = comprobante.bombero
    meses = comprobante.meses_pagados.all()
    
    # Obtener correos de Tesoreros
    tesoreros_emails = list(User.objects.filter(groups__name='Tesorero', is_active=True).values_list('email', flat=True))
    
    # El bombero solo recibe el correo si sigue activo
    bombero_email = [bombero.email] if bombero.is_active else []
    recipients = list(set(bombero_email + tesoreros_emails))
    recipients = [e for e in recipients if e]

    context = {
        'user': bombero,
        'comprobante': comprobante,
        'meses': meses,
    }

    subject = f"Comprobante Recibido - {bombero.first_name} {bombero.last_name}"
    return send_email_notification(subject, 'emails/comprobante_subido.html', context, recipients)

def send_comprobante_status_notification(comprobante):
    """
    Notifica al bombero si su comprobante fue aprobado o rechazado.
    """
    bombero = comprobante.bombero
    if not bombero.is_active:
        logger.info(f"El usuario {bombero.username} está inactivo; no se envía el correo.")
        return False
    if not bombero.email:
        return False

    context = {
        'user': bombero,
        'aprobado': comprobante.aprobado,
        'observacion': comprobante.observacion,
        'meses': comprobante.meses_pagados.all(),
    }

    status_str = "Aprobado" if comprobante.aprobado else "Rechazado"
    subject = f"Resultado de Revisión: Comprobante {status_str}"
    
    return send_email_notification(subject, 'emails/comprobante_resultado.html', context, [bombero.email])

def send_cuotas_registradas_notification(comprobante):
    """
    Notifica al bombero que se le han registrado cuotas (ComprobanteTesorero).
    """
    bombero = comprobante.bombero
    if not bombero.is_active:
        logger.info(f"El usuario {bombero.username} está inactivo; no se envía el correo.")
        return False
    if not bombero.email:
        return False

    context = {
        'user': bombero,
        'comprobante': comprobante,
        'meses': comprobante.meses_pagados.all(),
    }

    subject = "Registro de Cuotas Exitoso"
    return send_email_notification(subject, 'emails/cuotas_registradas.html', context, [bombero.email])

def send_archivo_notification_email(archivo):
    """
    Notifica a todos los usuarios activos que se ha subido un nuevo archivo.
    """
    User = get_user_model()
    # Obtener todos los correos de usuarios activos que tengan email
    recipients = list(User.objects.filter(is_active=True).exclude(email__isnull=True).exclude(email='').values_list('email', flat=True))
    
    if not recipients:
        return False

    base_url = getattr(settings, 'FRONTEND_BASE_URL', 'http://localhost:3000').rstrip('/')
    archivos_url = f"{base_url}/archivos"

    context = {
        'archivo': archivo,
        'archivos_url': archivos_url,
    }

    subject = f"Nuevo archivo disponible: {archivo.nombre}"
    return send_email_notification(subject, 'emails/archivo_uploaded.html', context, recipients)


def send_password_reset_email(user, app_key='intranet'):
    """
    Envía al usuario el enlace para definir/restablecer su contraseña.
    Lanza la excepción de envío si falla; el llamador decide cómo responder.
    """
    from django.contrib.auth.tokens import PasswordResetTokenGenerator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    profile = getattr(user, 'bombero', None)

    token = PasswordResetTokenGenerator().make_token(user)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    # Claves desconocidas caen en la intranet
    app = settings.PASSWORD_RESET_APPS.get(app_key, settings.PASSWORD_RESET_APPS['intranet'])
    reset_link = f"{app['url']}?uid={uid}&token={token}"

    context = {
        'name': user.get_full_name() or user.username,
        'rut': getattr(profile, 'rut', ''),
        'email': user.email,
        'reset_link': reset_link,
        'app_nombre': app['nombre'],
    }
    subject = f"Restablecer contraseña - {app['nombre']} Tercera Compañía"
    text_body = (
        f"Hola {context['name']},\n\n"
        f"Solicitaste restablecer tu contraseña desde {app['nombre']} de la Tercera Compañía. "
        "Es la misma contraseña para la Intranet y Cursos.\n"
        f"RUT: {context['rut']}\n"
        f"Email: {context['email']}\n\n"
        f"Para continuar, abre este enlace: {reset_link}\n\n"
        "Si no solicitaste este cambio, puedes ignorar este mensaje."
    )
    html_body = render_to_string('emails/password_reset.html', context)

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send(fail_silently=False)
