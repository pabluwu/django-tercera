"""
Lógica de negocio del LMS. Todo se decide en el servidor: bloqueo secuencial
de lecciones, vista previa, intentos y corrección de evaluaciones.
"""
import math
import random
import re
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied

from .models import (
    Alternativa, AvanceLeccion, Curso, Evaluacion, Inscripcion, Intento,
    IntentoExtra, Leccion, MensajeCurso, PreferenciaVista, ProgresoVideo, RegistroAuditoria, Respuesta,
)
from .permissions import roles_de


class ErrorNegocio(APIException):
    """Regla de negocio incumplida: responde 400 con {"detail": ...}."""
    status_code = 400
    default_detail = 'Solicitud inválida.'
    default_code = 'error_negocio'


class PlazoVencido(APIException):
    """El plazo del curso venció: 403 con {"detail": ..., "code": "plazo_vencido"}."""
    status_code = 403
    default_code = 'plazo_vencido'

    def __init__(self, detail=None):
        super().__init__({'detail': detail or MENSAJE_PLAZO_VENCIDO, 'code': 'plazo_vencido'})


MENSAJE_PLAZO_VENCIDO = 'El plazo del curso venció. Pide una extensión a tu profesor.'
TOLERANCIA_VIDEO_SEG = 5
PCT_VIDEO_COMPLETO = 0.9

# Mismo criterio que el frontend: mp4/webm/ogg/m4v por extensión, o Vimeo.
_RE_VIDEO_ARCHIVO = re.compile(r'\.(mp4|webm|ogg|m4v)(\?|#|$)', re.IGNORECASE)
_RE_VIMEO = re.compile(r'vimeo\.com', re.IGNORECASE)


# --------------------------------------------------------------------------
# Auditoría
# --------------------------------------------------------------------------

def auditar(usuario, accion, objeto='', detalle=None):
    RegistroAuditoria.objects.create(
        usuario=usuario if getattr(usuario, 'pk', None) else None,
        accion=accion,
        objeto=str(objeto)[:200],
        detalle=detalle or {},
    )


# --------------------------------------------------------------------------
# Usuario, vista activa y acceso a cursos
# --------------------------------------------------------------------------

def nombre_de(user):
    perfil = getattr(user, 'bombero', None)
    if perfil:
        partes = [perfil.nombres, perfil.apellido_paterno, perfil.apellido_materno]
        nombre = ' '.join(p for p in partes if p).strip()
        if nombre:
            return nombre
    return user.get_full_name() or user.username


def rut_de(user):
    perfil = getattr(user, 'bombero', None)
    return perfil.rut if perfil else ''


def vista_activa(user):
    """Vista elegida por el usuario; si ya no tiene ese rol, cae al primero disponible."""
    roles = roles_de(user)
    pref = PreferenciaVista.objects.filter(usuario=user).first()
    vista = pref.vista_activa if pref else 'alumno'
    if vista not in roles:
        vista = roles[0] if roles else 'alumno'
    return vista


def inscripcion_de(user, curso):
    return Inscripcion.objects.filter(usuario=user, curso=curso).first()


def es_preview(user, curso):
    """Vista previa: vista distinta de alumno, usuario no inscrito o profesor del curso."""
    return (
        vista_activa(user) != 'alumno'
        or not Inscripcion.objects.filter(usuario=user, curso=curso).exists()
        or curso.profesores.filter(pk=user.pk).exists()
    )


def cursos_visibles(user):
    """Publicados donde está inscrito; profesor ve los que dicta y admin todos (preview)."""
    filtro = Q(estado='publicado', inscripciones__usuario=user)
    roles = roles_de(user)
    if 'admin' in roles:
        return Curso.objects.all()
    if 'profesor' in roles:
        filtro |= Q(profesores=user)
    return Curso.objects.filter(filtro).distinct()


def puede_ver_curso(user, curso):
    return cursos_visibles(user).filter(pk=curso.pk).exists()


def obtener_curso_visible(user, curso_id):
    curso = Curso.objects.filter(pk=curso_id).first()
    if not curso or not puede_ver_curso(user, curso):
        raise NotFound('Curso no encontrado.')
    return curso


# --------------------------------------------------------------------------
# Plazos
# --------------------------------------------------------------------------

def aprobo_curso(user, curso):
    return Intento.objects.filter(usuario=user, evaluacion__curso=curso, anulado=False,
                                  enviado_en__isnull=False, aprobado=True).exists()


def fecha_limite_efectiva(inscripcion):
    """Inscripcion.fecha_limite o, si no hay, Curso.fecha_fin (None = sin plazo)."""
    return inscripcion.fecha_limite or inscripcion.curso.fecha_fin


def dias_restantes(inscripcion, hoy=None):
    limite = fecha_limite_efectiva(inscripcion)
    if not limite:
        return None
    return (limite - (hoy or timezone.localdate())).days


def esta_vencido(inscripcion, hoy=None):
    """Vence al terminar el día límite (hora de Chile). Quien aprobó nunca vence."""
    dias = dias_restantes(inscripcion, hoy)
    if dias is None or dias >= 0:
        return False
    return not aprobo_curso(inscripcion.usuario, inscripcion.curso)


def info_plazo(user, curso, preview=False):
    """{fecha_limite, dias_restantes, vencido} para courses/ y courses/{id}/."""
    insc = inscripcion_de(user, curso)
    if insc:
        limite, dias = fecha_limite_efectiva(insc), dias_restantes(insc)
        vencido = False if preview else esta_vencido(insc)
    else:
        limite = curso.fecha_fin
        dias = (limite - timezone.localdate()).days if limite else None
        vencido = False
    return {'fecha_limite': limite, 'dias_restantes': dias, 'vencido': vencido}


def verificar_plazo(user, curso):
    """403 plazo_vencido si el alumno (no en preview) tiene el plazo vencido y no aprobó."""
    if es_preview(user, curso):
        return
    insc = inscripcion_de(user, curso)
    if insc and esta_vencido(insc):
        raise PlazoVencido()


# --------------------------------------------------------------------------
# Video sin adelantar
# --------------------------------------------------------------------------

def controla_avance(leccion, preview):
    """True si es un video MP4/Vimeo y no es vista previa."""
    if preview or leccion.tipo != 'video' or not leccion.video_url:
        return False
    return bool(_RE_VIDEO_ARCHIVO.search(leccion.video_url) or _RE_VIMEO.search(leccion.video_url))


def segundos_vistos(user, leccion):
    pv = ProgresoVideo.objects.filter(usuario=user, leccion=leccion).first()
    return pv.segundos_max if pv else 0


def abrir_progreso_video(user, leccion):
    """Crea el registro al abrir la lección: ``actualizado`` marca desde cuándo corre el tiempo real."""
    pv, _ = ProgresoVideo.objects.get_or_create(usuario=user, leccion=leccion)
    return pv


def _numero(valor, nombre):
    try:
        n = float(valor)
    except (TypeError, ValueError):
        raise ErrorNegocio(f'{nombre} inválido.')
    if not math.isfinite(n) or n < 0:
        raise ErrorNegocio(f'{nombre} inválido.')
    return n


def registrar_progreso_video(user, leccion, segundos, duracion):
    """
    Guarda el máximo alcanzado. Acepta como mucho ``segundos_max + tiempo real
    transcurrido desde el registro anterior + 5 s``; lo que exceda se ignora
    (se responde el máximo vigente). La tolerancia usada se descuenta del
    tiempo futuro, así que llamadas frecuentes no acumulan ventaja.
    Devuelve segundos_max. En preview o videos sin control no escribe.
    """
    curso = leccion.modulo.curso
    verificar_plazo(user, curso)
    preview = es_preview(user, curso)
    segundos = _numero(segundos, 'segundos')
    duracion = _numero(duracion, 'duracion')
    if preview or not controla_avance(leccion, preview):
        return segundos if preview else segundos_vistos(user, leccion)
    with transaction.atomic():
        pv, _ = ProgresoVideo.objects.select_for_update().get_or_create(usuario=user, leccion=leccion)
        ahora = timezone.now()
        transcurrido = max(0.0, (ahora - pv.actualizado).total_seconds())
        permitido = pv.segundos_max + transcurrido + TOLERANCIA_VIDEO_SEG
        if duracion > 0:
            segundos = min(segundos, duracion)
            pv.duracion = duracion
        if segundos > pv.segundos_max and segundos <= permitido:
            exceso = max(0.0, segundos - pv.segundos_max - transcurrido)
            pv.segundos_max = segundos
            pv.actualizado = ahora + timedelta(seconds=exceso)
        elif segundos <= pv.segundos_max:
            pv.actualizado = ahora if transcurrido > 0 else pv.actualizado
        pv.save()
        return pv.segundos_max


def video_visto_suficiente(user, leccion):
    pv = ProgresoVideo.objects.filter(usuario=user, leccion=leccion).first()
    return bool(pv and pv.duracion > 0 and pv.segundos_max >= PCT_VIDEO_COMPLETO * pv.duracion)


# --------------------------------------------------------------------------
# Lecciones y avance
# --------------------------------------------------------------------------

def lecciones_ordenadas(curso):
    """Solo las publicadas, ordenadas por módulo y luego por lección."""
    return list(
        Leccion.objects.filter(modulo__curso=curso, publicada=True)
        .select_related('modulo')
        .order_by('modulo__orden', 'modulo_id', 'orden', 'id')
    )


def estado_lecciones(user, curso, preview=None):
    """
    Cada lección con ``completada`` y ``bloqueada``. Se desbloquea hasta la
    primera lección incompleta, incluida (cruza módulos). En preview nada se bloquea.
    """
    if preview is None:
        preview = es_preview(user, curso)
    lecciones = lecciones_ordenadas(curso)
    completadas = set(
        AvanceLeccion.objects.filter(usuario=user, leccion__in=lecciones)
        .values_list('leccion_id', flat=True)
    )
    resultado = []
    hay_incompleta_previa = False
    for lec in lecciones:
        completada = lec.id in completadas
        resultado.append({
            'leccion': lec,
            'completada': completada,
            'bloqueada': False if preview else hay_incompleta_previa,
        })
        if not completada:
            hay_incompleta_previa = True
    return resultado


def progreso(estados):
    total = len(estados)
    hechas = sum(1 for e in estados if e['completada'])
    pct = round(hechas * 100 / total) if total else 0
    return hechas, total, pct


def siguiente_leccion_pendiente(estados):
    for e in estados:
        if not e['completada']:
            return e['leccion'].id
    return None


def completar_leccion(user, leccion):
    """
    Marca la lección como vista. Devuelve (completada, preview, siguiente_id, progreso_pct).
    400 si está bloqueada; en preview no se escribe nada.
    """
    curso = leccion.modulo.curso
    verificar_plazo(user, curso)
    preview = es_preview(user, curso)
    estados = estado_lecciones(user, curso, preview)
    ids = [e['leccion'].id for e in estados]
    if leccion.id not in ids:
        raise NotFound('Lección no encontrada.')
    idx = ids.index(leccion.id)
    if estados[idx]['bloqueada']:
        raise ErrorNegocio('La lección está bloqueada: completa las anteriores primero.')
    if (not preview and not estados[idx]['completada'] and controla_avance(leccion, preview)
            and not video_visto_suficiente(user, leccion)):
        raise ErrorNegocio('Debes ver al menos el 90% del video para completar la lección.')
    if not preview and not estados[idx]['completada']:
        AvanceLeccion.objects.get_or_create(usuario=user, leccion=leccion)
        estados = estado_lecciones(user, curso, preview)
    siguiente_id = ids[idx + 1] if idx + 1 < len(ids) else None
    return estados[idx]['completada'], preview, siguiente_id, progreso(estados)[2]


# --------------------------------------------------------------------------
# Evaluaciones
# --------------------------------------------------------------------------

def evaluacion_de(curso):
    return curso.evaluaciones.order_by('id').first()


def correctas_requeridas(total, nota_minima_pct):
    """ceil(total * pct / 100) con enteros (36 * 70% -> 26)."""
    return -(-(total * nota_minima_pct) // 100)


def _preguntas_activas(evaluacion):
    return (
        evaluacion.preguntas.filter(activa=True)
        .prefetch_related('alternativas')
        .order_by('evaluacionpregunta__orden', 'id')
    )


def intentos_extra(user, evaluacion):
    return IntentoExtra.objects.filter(usuario=user, evaluacion=evaluacion).count()


def intentos_usados(user, evaluacion):
    """Los anulados no cuentan."""
    return Intento.objects.filter(usuario=user, evaluacion=evaluacion, anulado=False).count()


def intento_abierto(user, evaluacion):
    return Intento.objects.filter(
        usuario=user, evaluacion=evaluacion, anulado=False, enviado_en__isnull=True
    ).order_by('id').first()


def intentos_restantes(user, evaluacion):
    return max(0, evaluacion.intentos_max + intentos_extra(user, evaluacion) - intentos_usados(user, evaluacion))


def estado_examen(user, evaluacion, preview):
    curso = evaluacion.curso
    total = _preguntas_activas(evaluacion).count()
    enviados = list(
        Intento.objects.filter(usuario=user, evaluacion=evaluacion, anulado=False, enviado_en__isnull=False)
        .order_by('id')
    )
    aprobado = any(i.aprobado for i in enviados)
    extra = intentos_extra(user, evaluacion)
    usados = intentos_usados(user, evaluacion)
    restantes = max(0, evaluacion.intentos_max + extra - usados)
    abierto = intento_abierto(user, evaluacion)

    disponible, motivo = True, None
    insc = None if preview else inscripcion_de(user, curso)
    if not preview:
        if insc and esta_vencido(insc):
            disponible, motivo = False, 'El plazo del curso venció. Pide una extensión a tu profesor.'
        elif abierto:
            pass
        elif total == 0:
            disponible, motivo = False, 'La evaluación aún no tiene preguntas.'
        elif aprobado:
            disponible, motivo = False, 'Ya aprobaste esta evaluación.'
        elif restantes <= 0:
            disponible, motivo = False, 'No te quedan intentos.'
        elif evaluacion.requiere_lecciones and not all(
            e['completada'] for e in estado_lecciones(user, curso, False)
        ):
            disponible, motivo = False, 'Debes completar todas las lecciones para rendir el examen.'

    return {
        'id': evaluacion.id,
        'titulo': evaluacion.titulo,
        'curso_id': curso.id,
        'disponible': disponible,
        'motivo': motivo,
        'nota_minima_pct': evaluacion.nota_minima_pct,
        'correctas_requeridas': correctas_requeridas(total, evaluacion.nota_minima_pct),
        'total_preguntas': total,
        'intentos_max': evaluacion.intentos_max,
        'intentos_extra': extra,
        'intentos_usados': usados,
        'intentos_restantes': restantes,
        'aprobado': aprobado,
        'mejor_porcentaje': max((i.porcentaje for i in enviados), default=None),
        'intento_abierto_id': abierto.id if abierto else None,
        'intentos': [
            {'id': i.id, 'enviado_en': i.enviado_en, 'correctas': i.correctas, 'total': i.total,
             'porcentaje': i.porcentaje, 'aprobado': i.aprobado}
            for i in enviados
        ],
        'preview': preview,
    }


def armar_snapshot(evaluacion):
    """
    Preguntas y alternativas tal como las verá el alumno (orden aleatorio según
    la configuración). Nunca incluye ``es_correcta``.
    """
    preguntas = list(_preguntas_activas(evaluacion))
    if evaluacion.aleatorio_preguntas:
        random.shuffle(preguntas)
    snapshot = []
    for p in preguntas:
        alternativas = list(p.alternativas.all())
        if evaluacion.aleatorio_alternativas and p.tipo != 'vf':
            random.shuffle(alternativas)
        snapshot.append({
            'id': p.id,
            'enunciado': p.enunciado,
            'tipo': p.tipo,
            'explicacion': p.explicacion,
            'alternativas': [{'id': a.id, 'texto': a.texto} for a in alternativas],
        })
    return snapshot


def preguntas_publicas(snapshot):
    """Lo que se envía al frontend: sin explicación ni es_correcta."""
    return [
        {'id': p['id'], 'enunciado': p['enunciado'], 'tipo': p['tipo'], 'alternativas': p['alternativas']}
        for p in snapshot
    ]


def iniciar_intento(user, evaluacion):
    """
    Crea el intento (o retoma el abierto). Atómico: bloquea la Inscripción del
    alumno para que dos solicitudes simultáneas no consuman dos intentos.
    """
    with transaction.atomic():
        try:
            Inscripcion.objects.select_for_update().get(usuario=user, curso=evaluacion.curso)
        except Inscripcion.DoesNotExist:
            raise PermissionDenied('No estás inscrito en este curso.')
        abierto = intento_abierto(user, evaluacion)
        if abierto:
            return abierto
        estado = estado_examen(user, evaluacion, preview=False)
        if not estado['disponible']:
            raise ErrorNegocio(estado['motivo'])
        snapshot = armar_snapshot(evaluacion)
        return Intento.objects.create(usuario=user, evaluacion=evaluacion, snapshot=snapshot,
                                      total=len(snapshot))


def enviar_intento(user, intento_id, respuestas):
    """Corrige contra la BD (nunca confía en el cliente). Atómico y de un solo uso."""
    with transaction.atomic():
        intento = (
            Intento.objects.select_for_update().select_related('evaluacion')
            .filter(pk=intento_id, usuario=user).first()
        )
        if not intento:
            raise NotFound('Intento no encontrado.')
        verificar_plazo(user, intento.evaluacion.curso)
        if intento.anulado:
            raise ErrorNegocio('El intento fue anulado.')
        if intento.enviado_en:
            raise ErrorNegocio('El intento ya fue enviado.')
        if not isinstance(respuestas, dict):
            raise ErrorNegocio('Formato de respuestas inválido.')

        snapshot = intento.snapshot
        correctas_db = {}
        for pid, aid in Alternativa.objects.filter(
            pregunta_id__in=[p['id'] for p in snapshot], es_correcta=True
        ).values_list('pregunta_id', 'id'):
            correctas_db.setdefault(pid, set()).add(aid)

        filas, correctas = [], 0
        for p in snapshot:
            crudo = respuestas.get(str(p['id']))
            elegida = None
            if crudo not in (None, ''):
                try:
                    elegida = int(crudo)
                except (TypeError, ValueError):
                    raise ErrorNegocio('Alternativa inválida.')
                if elegida not in {a['id'] for a in p['alternativas']}:
                    raise ErrorNegocio('Alternativa inválida para la pregunta.')
            ok = elegida is not None and elegida in correctas_db.get(p['id'], set())
            correctas += 1 if ok else 0
            filas.append(Respuesta(intento=intento, pregunta_id=p['id'], alternativa_id=elegida,
                                   es_correcta=ok))
        Respuesta.objects.bulk_create(filas)

        total = len(snapshot)
        intento.correctas = correctas
        intento.total = total
        intento.porcentaje = round(correctas * 100 / total, 2) if total else 0
        intento.aprobado = correctas >= correctas_requeridas(total, intento.evaluacion.nota_minima_pct)
        intento.enviado_en = timezone.now()
        intento.save()
        auditar(user, 'intento_enviado', f'Intento {intento.id}',
                {'evaluacion': intento.evaluacion_id, 'correctas': correctas, 'total': total,
                 'aprobado': intento.aprobado})
        return intento


def detalle_intento(intento):
    """Objeto de ``attempts/{id}/``; la retroalimentación solo si la config lo permite."""
    ev = intento.evaluacion
    restantes = intentos_restantes(intento.usuario, ev)
    retro = None
    if intento.enviado_en and ev.mostrar_respuestas and (intento.aprobado or restantes == 0):
        elegidas = {r.pregunta_id: r for r in intento.respuestas.all()}
        correctas = {}
        for pid, aid in Alternativa.objects.filter(
            pregunta_id__in=[p['id'] for p in intento.snapshot], es_correcta=True
        ).order_by('-id').values_list('pregunta_id', 'id'):
            correctas[pid] = aid
        retro = []
        for p in intento.snapshot:
            r = elegidas.get(p['id'])
            retro.append({
                'pregunta_id': p['id'],
                'enunciado': p['enunciado'],
                'explicacion': p.get('explicacion', ''),
                'alternativas': p['alternativas'],
                'alternativa_elegida_id': r.alternativa_id if r else None,
                'alternativa_correcta_id': correctas.get(p['id']),
                'es_correcta': bool(r and r.es_correcta),
            })
    return {
        'id': intento.id,
        'evaluacion_id': ev.id,
        'curso_id': ev.curso_id,
        'enviado_en': intento.enviado_en,
        'correctas': intento.correctas,
        'total': intento.total,
        'porcentaje': intento.porcentaje,
        'aprobado': intento.aprobado,
        'correctas_requeridas': correctas_requeridas(intento.total, ev.nota_minima_pct),
        'intentos_restantes': restantes,
        'retroalimentacion': retro,
    }


# --------------------------------------------------------------------------
# Estado del curso para el alumno
# --------------------------------------------------------------------------

def estado_alumno(user, curso, estados=None, con_plazo=True):
    """en_curso -> examen_disponible -> aprobado/reprobado -> completado; o vencido sin aprobar."""
    if estados is None:
        estados = estado_lecciones(user, curso, preview=False)
    if con_plazo:
        insc = inscripcion_de(user, curso)
        if insc and esta_vencido(insc):
            return 'vencido'
    ev = evaluacion_de(curso)
    if not ev:
        return 'en_curso'
    ex = estado_examen(user, ev, preview=False)
    if ex['aprobado']:
        insc = inscripcion_de(user, curso)
        return 'completado' if insc and insc.asistio_presencial else 'aprobado'
    if ex['intentos_restantes'] <= 0 and ex['intentos_usados'] > 0:
        return 'reprobado'
    if all(e['completada'] for e in estados):
        return 'examen_disponible'
    return 'en_curso'


def resumen_alumno(inscripcion):
    """Fila de ``manage/courses/{id}/students/``."""
    user, curso = inscripcion.usuario, inscripcion.curso
    estados = estado_lecciones(user, curso, preview=False)
    hechas, _total, pct = progreso(estados)
    ev = evaluacion_de(curso)
    intentos = []
    if ev:
        intentos = list(Intento.objects.filter(usuario=user, evaluacion=ev, anulado=False,
                                               enviado_en__isnull=False).order_by('id'))
    return {
        'inscripcion_id': inscripcion.id,
        'usuario_id': user.id,
        'nombre': nombre_de(user),
        'rut': rut_de(user),
        'progreso_pct': pct,
        'lecciones_completadas': hechas,
        'intentos': [{'id': i.id, 'porcentaje': i.porcentaje, 'aprobado': i.aprobado,
                      'enviado_en': i.enviado_en} for i in intentos],
        'aprobado': any(i.aprobado for i in intentos),
        'mejor_porcentaje': max((i.porcentaje for i in intentos), default=None),
        'asistio_presencial': inscripcion.asistio_presencial,
        'fecha_asistencia': inscripcion.fecha_asistencia,
        'estado_alumno': estado_alumno(user, curso, estados),
        'fecha_limite': fecha_limite_efectiva(inscripcion),
        'dias_restantes': dias_restantes(inscripcion),
        'vencido': esta_vencido(inscripcion),
    }


# --------------------------------------------------------------------------
# Mensajes masivos
# --------------------------------------------------------------------------

FILTROS_MENSAJE = ('todos', 'sin_terminar', 'no_aprobados', 'vencidos')


def destinatarios_por_filtro(curso, filtro):
    """
    Inscripciones (con usuario) a las que corresponde el mensaje. Los profesores
    del curso se excluyen (no son alumnos: ven el curso en vista previa).
    """
    if filtro not in FILTROS_MENSAJE:
        raise ErrorNegocio('Filtro inválido.')
    profesores = set(curso.profesores.values_list('id', flat=True))
    inscripciones = (
        Inscripcion.objects.filter(curso=curso, usuario__is_active=True).exclude(usuario_id__in=profesores)
        .select_related('usuario__bombero', 'curso').order_by('id')
    )
    if filtro == 'todos':
        return list(inscripciones)
    resultado = []
    for insc in inscripciones:
        if filtro == 'vencidos':
            ok = esta_vencido(insc)
        elif filtro == 'no_aprobados':
            ok = not aprobo_curso(insc.usuario, curso)
        else:  # sin_terminar
            ok = not all(e['completada'] for e in estado_lecciones(insc.usuario, curso, False))
        if ok:
            resultado.append(insc)
    return resultado


def url_curso(curso):
    from django.conf import settings
    return f"{settings.CURSOS_FRONTEND_URL.rstrip('/')}/cursos/{curso.id}"


def enviar_mensaje_curso(curso, autor, asunto, cuerpo, filtro):
    """Crea el MensajeCurso y envía un correo por alumno. Devuelve (mensaje, enviados, sin_correo)."""
    from bomberos.utils import send_email_notification

    inscripciones = destinatarios_por_filtro(curso, filtro)
    mensaje = MensajeCurso.objects.create(curso=curso, autor=autor, asunto=asunto, cuerpo=cuerpo,
                                          filtro=filtro)
    mensaje.destinatarios.set([i.usuario_id for i in inscripciones])
    enviados = sin_correo = 0
    for insc in inscripciones:
        user = insc.usuario
        if not (user.email or '').strip():
            sin_correo += 1
            continue
        ok = send_email_notification(
            f'{curso.titulo}: {asunto}', 'emails/curso_mensaje.html',
            {'nombre': nombre_de(user), 'curso': curso, 'asunto': asunto, 'cuerpo': cuerpo,
             'autor_nombre': nombre_de(autor), 'url_curso': url_curso(curso)},
            [user.email.strip()], text_body=cuerpo)
        enviados += 1 if ok else 0
    mensaje.enviados = enviados
    mensaje.save(update_fields=['enviados'])
    auditar(autor, 'mensaje_enviado', f'{curso.titulo}: {asunto}'[:200],
            {'curso': curso.id, 'filtro': filtro, 'enviados': enviados, 'sin_correo': sin_correo,
             'mensaje': mensaje.id})
    return mensaje, enviados, sin_correo


def contar_destinatarios(curso, filtro):
    inscripciones = destinatarios_por_filtro(curso, filtro)
    con_correo = sum(1 for i in inscripciones if (i.usuario.email or '').strip())
    return {'total': len(inscripciones), 'con_correo': con_correo,
            'sin_correo': len(inscripciones) - con_correo}
