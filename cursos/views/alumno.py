from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from .. import services
from ..models import CursoModulo, Evaluacion, Intento, Leccion, MensajeCurso
from ..permissions import BASE_PERMISSIONS, es_admin
from ..serializers.alumno import EnviarIntentoSerializer, url_absoluta


class CursoAlumnoViewSet(viewsets.ViewSet):
    """courses/ y courses/{id}/ (respetan la vista previa)."""
    permission_classes = BASE_PERMISSIONS
    lookup_value_regex = r"\d+"

    def list(self, request):
        user = request.user
        resultado = []
        for curso in services.cursos_visibles(user).order_by('id'):
            preview = services.es_preview(user, curso)
            estados = services.estado_lecciones(user, curso, preview)
            hechas, total, pct = services.progreso(estados)
            resultado.append({
                'id': curso.id,
                'titulo': curso.titulo,
                'descripcion': curso.descripcion,
                'imagen': url_absoluta(request, curso.imagen),
                'progreso_pct': pct,
                'lecciones_total': total,
                'lecciones_completadas': hechas,
                'estado_alumno': services.estado_alumno(user, curso, estados, con_plazo=not preview),
                'preview': preview,
                **services.info_plazo(user, curso, preview),
            })
        return Response(resultado)

    def retrieve(self, request, pk=None):
        user = request.user
        curso = services.obtener_curso_visible(user, pk)
        preview = services.es_preview(user, curso)
        estados = services.estado_lecciones(user, curso, preview)
        _hechas, _total, pct = services.progreso(estados)
        por_modulo = {}
        for e in estados:
            lec = e['leccion']
            por_modulo.setdefault(lec.modulo_id, []).append({
                'id': lec.id,
                'orden': lec.orden,
                'titulo': lec.titulo,
                'tipo': lec.tipo,
                'duracion_min': lec.duracion_min,
                'completada': e['completada'],
                'bloqueada': e['bloqueada'],
            })
        modulos = [
            {'id': m.id, 'orden': m.orden, 'codigo': m.codigo, 'titulo': m.titulo,
             'descripcion': m.descripcion, 'lecciones': por_modulo.get(m.id, [])}
            for m in CursoModulo.objects.filter(curso=curso).order_by('orden', 'id')
        ]
        ev = services.evaluacion_de(curso)
        return Response({
            'id': curso.id,
            'titulo': curso.titulo,
            'descripcion': curso.descripcion,
            'imagen': url_absoluta(request, curso.imagen),
            'preview': preview,
            'progreso_pct': pct,
            'estado_alumno': services.estado_alumno(user, curso, estados, con_plazo=not preview),
            **services.info_plazo(user, curso, preview),
            'siguiente_leccion_id': services.siguiente_leccion_pendiente(estados),
            'evaluacion': {'id': ev.id, 'titulo': ev.titulo} if ev else None,
            'modulos': modulos,
        })

    @action(detail=True, methods=['get'])
    def messages(self, request, pk=None):
        """Avisos del curso que le correspondían a este usuario según el filtro con que se enviaron."""
        curso = services.obtener_curso_visible(request.user, pk)
        mensajes = (
            MensajeCurso.objects.filter(curso=curso, destinatarios=request.user)
            .select_related('autor__bombero').order_by('-fecha', '-id')
        )
        return Response([
            {'id': m.id, 'asunto': m.asunto, 'cuerpo': m.cuerpo,
             'autor_nombre': services.nombre_de(m.autor) if m.autor else '', 'fecha': m.fecha}
            for m in mensajes
        ])


class LeccionAlumnoViewSet(viewsets.ViewSet):
    permission_classes = BASE_PERMISSIONS
    lookup_value_regex = r"\d+"

    def _leccion(self, request, pk):
        leccion = Leccion.objects.select_related('modulo__curso').filter(pk=pk, publicada=True).first()
        if not leccion or not services.puede_ver_curso(request.user, leccion.modulo.curso):
            raise NotFound('Lección no encontrada.')
        return leccion

    def retrieve(self, request, pk=None):
        leccion = self._leccion(request, pk)
        curso = leccion.modulo.curso
        services.verificar_plazo(request.user, curso)
        preview = services.es_preview(request.user, curso)
        estados = services.estado_lecciones(request.user, curso, preview)
        ids = [e['leccion'].id for e in estados]
        idx = ids.index(leccion.id)
        if estados[idx]['bloqueada']:
            # Sin video_url ni archivo: el bloqueo real lo aplica el servidor.
            raise PermissionDenied('Esta lección está bloqueada: completa las anteriores primero.')
        hay_sig = idx + 1 < len(ids)
        controla = services.controla_avance(leccion, preview)
        vistos = 0
        if controla:
            vistos = services.abrir_progreso_video(request.user, leccion).segundos_max
        return Response({
            'id': leccion.id,
            'curso_id': curso.id,
            'modulo': {'id': leccion.modulo_id, 'codigo': leccion.modulo.codigo,
                       'titulo': leccion.modulo.titulo},
            'titulo': leccion.titulo,
            'descripcion': leccion.descripcion,
            'tipo': leccion.tipo,
            'video_url': leccion.video_url,
            'archivo_url': url_absoluta(request, leccion.archivo),
            'duracion_min': leccion.duracion_min,
            'completada': estados[idx]['completada'],
            'segundos_vistos': vistos,
            'controla_avance': controla,
            'preview': preview,
            'anterior_id': ids[idx - 1] if idx > 0 else None,
            'siguiente_id': ids[idx + 1] if hay_sig else None,
            'siguiente_bloqueada': estados[idx + 1]['bloqueada'] if hay_sig else False,
        })

    @action(detail=True, methods=['post'])
    def progress(self, request, pk=None):
        leccion = self._leccion(request, pk)
        curso = leccion.modulo.curso
        services.verificar_plazo(request.user, curso)
        preview = services.es_preview(request.user, curso)
        estados = services.estado_lecciones(request.user, curso, preview)
        if next(e for e in estados if e['leccion'].id == leccion.id)['bloqueada']:
            raise PermissionDenied('Esta lección está bloqueada: completa las anteriores primero.')
        segundos = services.registrar_progreso_video(
            request.user, leccion, request.data.get('segundos'), request.data.get('duracion', 0))
        return Response({'segundos_max': segundos})

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        leccion = self._leccion(request, pk)
        completada, preview, siguiente_id, pct = services.completar_leccion(request.user, leccion)
        return Response({'completada': completada, 'preview': preview,
                         'siguiente_id': siguiente_id, 'progreso_pct': pct})


class ExamenAlumnoViewSet(viewsets.ViewSet):
    permission_classes = BASE_PERMISSIONS
    lookup_value_regex = r"\d+"

    def _evaluacion(self, request, pk):
        ev = Evaluacion.objects.select_related('curso').filter(pk=pk).first()
        if not ev or not services.puede_ver_curso(request.user, ev.curso):
            raise NotFound('Evaluación no encontrada.')
        return ev

    @action(detail=True, methods=['get'])
    def status(self, request, pk=None):
        ev = self._evaluacion(request, pk)
        preview = services.es_preview(request.user, ev.curso)
        return Response(services.estado_examen(request.user, ev, preview))

    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        ev = self._evaluacion(request, pk)
        services.verificar_plazo(request.user, ev.curso)
        if services.es_preview(request.user, ev.curso):
            # Vista previa: se arman las preguntas pero no se crea ningún intento.
            snapshot = services.armar_snapshot(ev)
            return Response({'intento_id': None, 'preview': True,
                             'preguntas': services.preguntas_publicas(snapshot)})
        intento = services.iniciar_intento(request.user, ev)
        return Response({'intento_id': intento.id, 'preview': False,
                         'preguntas': services.preguntas_publicas(intento.snapshot)})


class IntentoAlumnoViewSet(viewsets.ViewSet):
    permission_classes = BASE_PERMISSIONS
    lookup_value_regex = r"\d+"

    @action(detail=True, methods=['post'])
    def submit(self, request, pk=None):
        ser = EnviarIntentoSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        intento = services.enviar_intento(request.user, pk, ser.validated_data['respuestas'])
        return Response(services.detalle_intento(intento))

    def retrieve(self, request, pk=None):
        intento = Intento.objects.select_related('evaluacion').filter(pk=pk).first()
        if not intento or not (intento.usuario_id == request.user.id or es_admin(request.user)):
            raise NotFound('Intento no encontrado.')
        if not intento.enviado_en:
            raise ValidationError({'detail': 'El intento aún no fue enviado.'})
        return Response(services.detalle_intento(intento))
