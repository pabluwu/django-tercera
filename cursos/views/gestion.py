import csv
import io
import random
from datetime import date

from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from .. import services
from ..models import (
    Alternativa, Curso, CursoModulo, Evaluacion, Inscripcion, Leccion, MensajeCurso, Pregunta,
    Respuesta,
)
from ..permissions import (
    BASE_PERMISSIONS, IsProfesorOAdmin, PuedeGestionarCurso, es_admin, puede_gestionar_curso,
)
from ..serializers.gestion import (
    CursoDetalleSerializer, CursoGestionSerializer, EvaluacionSerializer, InscripcionSerializer,
    LeccionGestionSerializer, MensajeCursoCrearSerializer, ModuloGestionSerializer,
    PreguntaSerializer,
)

PARSERS = [JSONParser, MultiPartParser, FormParser]


def _bool_param(valor):
    return str(valor).lower() in ('1', 'true', 'si', 'sí')


class GestionBase:
    """
    Base de manage/*: profesor/admin autenticado con el módulo activo.
    En listados el profesor solo ve lo de sus cursos; en detalle se responde 403
    (PuedeGestionarCurso) si el curso no es suyo.
    """
    permission_classes = BASE_PERMISSIONS + [IsProfesorOAdmin, PuedeGestionarCurso]
    parser_classes = PARSERS
    lookup_value_regex = r'\d+'
    # Ruta ORM desde el modelo hasta Curso (para filtrar por profesor).
    curso_lookup = 'curso'

    def curso_de(self, obj):
        return obj.curso

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == 'list':
            if not es_admin(self.request.user):
                qs = qs.filter(**{f'{self.curso_lookup}__profesores': self.request.user})
            qs = self.filtrar(qs, self.request.query_params)
        return qs

    def filtrar(self, qs, params):
        return qs

    def exigir_gestion(self, curso):
        if not puede_gestionar_curso(self.request.user, curso):
            raise PermissionDenied('No puedes gestionar este curso.')


class ReordenarMixin:
    """POST reorder/ {ids:[...]}: asigna orden 1..n según la lista."""

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        ids = request.data.get('ids')
        if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
            raise ValidationError({'detail': 'Debes enviar una lista de ids sin repetir.'})
        try:
            ids = [int(i) for i in ids]
        except (TypeError, ValueError):
            raise ValidationError({'detail': 'Ids inválidos.'})
        objs = {o.id: o for o in self.queryset.model.objects.filter(pk__in=ids)}
        if len(objs) != len(ids):
            raise ValidationError({'detail': 'Hay ids que no existen.'})
        for o in objs.values():
            self.exigir_gestion(self.curso_de(o))
        for pos, i in enumerate(ids, start=1):
            objs[i].orden = pos
        self.queryset.model.objects.bulk_update(objs.values(), ['orden'])
        return Response({'detail': 'Orden actualizado.'})


def _siguiente_orden(qs):
    return (qs.aggregate(m=Max('orden'))['m'] or 0) + 1


# --------------------------------------------------------------------------
# Cursos
# --------------------------------------------------------------------------

class CursoGestionViewSet(GestionBase, viewsets.ModelViewSet):
    queryset = Curso.objects.all().prefetch_related('profesores')
    serializer_class = CursoGestionSerializer

    def curso_de(self, obj):
        return obj

    def get_serializer_class(self):
        return CursoDetalleSerializer if self.action == 'retrieve' else CursoGestionSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == 'retrieve':
            qs = qs.prefetch_related('modulos__lecciones')
        return qs

    def filtrar(self, qs, params):
        return qs  # curso_lookup vacío: se resuelve en get_queryset de abajo

    def list(self, request, *args, **kwargs):
        qs = Curso.objects.all().prefetch_related('profesores')
        if not es_admin(request.user):
            qs = qs.filter(profesores=request.user)
        return Response(CursoGestionSerializer(qs, many=True, context={'request': request}).data)

    def perform_create(self, serializer):
        curso = serializer.save()
        if not es_admin(self.request.user):
            curso.profesores.add(self.request.user)
        services.auditar(self.request.user, 'curso_creado', curso.titulo, {'curso': curso.id})

    def perform_update(self, serializer):
        curso = serializer.save()
        services.auditar(self.request.user, 'curso_editado', curso.titulo, {'curso': curso.id})

    def destroy(self, request, *args, **kwargs):
        if not es_admin(request.user):
            raise PermissionDenied('Solo un admin puede eliminar cursos.')
        curso = self.get_object()
        services.auditar(request.user, 'curso_eliminado', curso.titulo, {'curso': curso.id})
        curso.delete()
        return Response(status=204)

    @action(detail=True, methods=['get'])
    def students(self, request, pk=None):
        curso = self.get_object()
        inscripciones = (
            Inscripcion.objects.filter(curso=curso)
            .select_related('usuario__bombero', 'curso').order_by('id')
        )
        return Response([services.resumen_alumno(i) for i in inscripciones])

    def _filtro_param(self, valor):
        if valor not in services.FILTROS_MENSAJE:
            raise ValidationError({'detail': 'Filtro inválido.'})
        return valor

    @action(detail=True, methods=['get', 'post'], url_path='messages')
    def messages(self, request, pk=None):
        curso = self.get_object()
        if request.method == 'POST':
            ser = MensajeCursoCrearSerializer(data=request.data)
            ser.is_valid(raise_exception=True)
            d = ser.validated_data
            mensaje, enviados, sin_correo = services.enviar_mensaje_curso(
                curso, request.user, d['asunto'], d['cuerpo'], d['filtro'])
            return Response({'id': mensaje.id, 'enviados': enviados, 'sin_correo': sin_correo},
                            status=201)
        mensajes = MensajeCurso.objects.filter(curso=curso).select_related('autor__bombero')
        return Response([
            {'id': m.id, 'asunto': m.asunto, 'cuerpo': m.cuerpo, 'filtro': m.filtro,
             'autor_nombre': services.nombre_de(m.autor) if m.autor else '',
             'enviados': m.enviados, 'fecha': m.fecha}
            for m in mensajes
        ])

    @action(detail=True, methods=['get'], url_path='messages/recipients')
    def message_recipients(self, request, pk=None):
        curso = self.get_object()
        filtro = self._filtro_param(request.query_params.get('filtro', 'todos'))
        return Response(services.contar_destinatarios(curso, filtro))

    @action(detail=True, methods=['get'])
    def stats(self, request, pk=None):
        curso = self.get_object()
        ev_ids = list(curso.evaluaciones.values_list('id', flat=True))
        stats = {
            r['pregunta_id']: r for r in
            Respuesta.objects.filter(
                intento__evaluacion_id__in=ev_ids, intento__anulado=False,
                intento__enviado_en__isnull=False, pregunta__isnull=False,
            ).values('pregunta_id').annotate(
                respuestas=Count('id'), correctas=Count('id', filter=Q(es_correcta=True)))
        }
        preguntas = Pregunta.objects.filter(evaluaciones__in=ev_ids).select_related('modulo').distinct()
        resultado = []
        for p in preguntas.order_by('id'):
            s = stats.get(p.id, {'respuestas': 0, 'correctas': 0})
            resultado.append({
                'pregunta_id': p.id,
                'enunciado': p.enunciado,
                'modulo_codigo': p.modulo.codigo if p.modulo else '',
                'respuestas': s['respuestas'],
                'correctas': s['correctas'],
                'pct_acierto': round(s['correctas'] * 100 / s['respuestas'], 1) if s['respuestas'] else 0,
            })
        return Response(resultado)

    @action(detail=True, methods=['get'])
    def export(self, request, pk=None):
        curso = self.get_object()
        inscripciones = (
            Inscripcion.objects.filter(curso=curso)
            .select_related('usuario__bombero', 'curso').order_by('id')
        )
        wb = Workbook()
        ws = wb.active
        ws.title = 'Alumnos'
        ws.append(['Nombre', 'RUT', 'Progreso %', 'Lecciones completadas', 'Intentos',
                   'Mejor %', 'Aprobado', 'Asistió presencial', 'Fecha asistencia', 'Estado'])
        for insc in inscripciones:
            r = services.resumen_alumno(insc)
            ws.append([
                r['nombre'], r['rut'], r['progreso_pct'], r['lecciones_completadas'],
                len(r['intentos']), r['mejor_porcentaje'],
                'Sí' if r['aprobado'] else 'No',
                'Sí' if r['asistio_presencial'] else 'No',
                r['fecha_asistencia'].isoformat() if r['fecha_asistencia'] else '',
                r['estado_alumno'],
            ])
        respuesta = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        respuesta['Content-Disposition'] = f'attachment; filename="curso_{curso.id}_alumnos.xlsx"'
        wb.save(respuesta)
        return respuesta


# --------------------------------------------------------------------------
# Módulos y lecciones
# --------------------------------------------------------------------------

class ModuloGestionViewSet(ReordenarMixin, GestionBase, viewsets.ModelViewSet):
    queryset = CursoModulo.objects.select_related('curso')
    serializer_class = ModuloGestionSerializer

    def filtrar(self, qs, params):
        if params.get('curso'):
            qs = qs.filter(curso_id=params['curso'])
        return qs

    def perform_create(self, serializer):
        datos = serializer.validated_data
        extra = {} if 'orden' in datos else {'orden': _siguiente_orden(
            CursoModulo.objects.filter(curso=datos['curso']))}
        serializer.save(**extra)


class LeccionGestionViewSet(ReordenarMixin, GestionBase, viewsets.ModelViewSet):
    queryset = Leccion.objects.select_related('modulo__curso')
    serializer_class = LeccionGestionSerializer
    curso_lookup = 'modulo__curso'

    def curso_de(self, obj):
        return obj.modulo.curso

    def filtrar(self, qs, params):
        if params.get('curso'):
            qs = qs.filter(modulo__curso_id=params['curso'])
        if params.get('modulo'):
            qs = qs.filter(modulo_id=params['modulo'])
        return qs

    def perform_create(self, serializer):
        datos = serializer.validated_data
        extra = {} if 'orden' in datos else {'orden': _siguiente_orden(
            Leccion.objects.filter(modulo=datos['modulo']))}
        serializer.save(**extra)


# --------------------------------------------------------------------------
# Banco de preguntas
# --------------------------------------------------------------------------

def _filas_archivo(archivo):
    """Filas (dict con claves en minúscula) de un CSV o XLSX subido."""
    nombre = archivo.name.lower()
    if nombre.endswith('.xlsx'):
        ws = load_workbook(archivo, read_only=True, data_only=True).active
        filas = list(ws.iter_rows(values_only=True))
        if not filas:
            return []
        cabecera = [str(c).strip().lower() if c is not None else '' for c in filas[0]]
        return [
            {cabecera[i]: ('' if v is None else str(v).strip()) for i, v in enumerate(fila)
             if i < len(cabecera) and cabecera[i]}
            for fila in filas[1:]
        ]
    if nombre.endswith('.csv'):
        texto = archivo.read().decode('utf-8-sig')
        try:
            dialecto = csv.Sniffer().sniff(texto[:2048], delimiters=',;\t')
        except csv.Error:
            dialecto = csv.excel
        lector = csv.DictReader(io.StringIO(texto), dialect=dialecto)
        return [
            {(k or '').strip().lower(): (v or '').strip() for k, v in fila.items() if k}
            for fila in lector
        ]
    raise ValidationError({'detail': 'El archivo debe ser .csv o .xlsx.'})


def _resolver_modulo(curso, codigo):
    if not codigo:
        return None
    modulos = list(CursoModulo.objects.filter(curso=curso))
    por_codigo = [m for m in modulos if m.codigo.lower() == codigo.lower()]
    if len(por_codigo) == 1:
        return por_codigo[0]
    if len(por_codigo) > 1:
        # Código repetido (p. ej. CALMA tiene dos "A"): se acepta el número de orden del módulo.
        raise ValueError(f"El código '{codigo}' es ambiguo; usa el número de orden del módulo.")
    if codigo.isdigit():
        por_orden = [m for m in modulos if m.orden == int(codigo)]
        if len(por_orden) == 1:
            return por_orden[0]
    raise ValueError(f"No existe el módulo '{codigo}'.")


class PreguntaGestionViewSet(GestionBase, viewsets.ModelViewSet):
    queryset = Pregunta.objects.select_related('curso', 'modulo').prefetch_related('alternativas')
    serializer_class = PreguntaSerializer

    def filtrar(self, qs, params):
        if params.get('curso'):
            qs = qs.filter(curso_id=params['curso'])
        if params.get('modulo'):
            qs = qs.filter(modulo_id=params['modulo'])
        if params.get('tipo'):
            qs = qs.filter(tipo=params['tipo'])
        if params.get('activa') not in (None, ''):
            qs = qs.filter(activa=_bool_param(params['activa']))
        return qs

    def perform_create(self, serializer):
        p = serializer.save(autor=self.request.user)
        services.auditar(self.request.user, 'pregunta_creada', f'Pregunta {p.id}', {'curso': p.curso_id})

    def perform_update(self, serializer):
        p = serializer.save()
        services.auditar(self.request.user, 'pregunta_editada', f'Pregunta {p.id}', {'curso': p.curso_id})

    def perform_destroy(self, instance):
        services.auditar(self.request.user, 'pregunta_eliminada', f'Pregunta {instance.id}',
                         {'curso': instance.curso_id, 'enunciado': instance.enunciado[:100]})
        instance.delete()

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def duplicate(self, request, pk=None):
        original = self.get_object()
        copia = Pregunta.objects.create(
            curso=original.curso, modulo=original.modulo, tipo=original.tipo,
            enunciado=f'{original.enunciado} (copia)', explicacion=original.explicacion,
            activa=original.activa, autor=request.user)
        for a in original.alternativas.all():
            Alternativa.objects.create(pregunta=copia, texto=a.texto, es_correcta=a.es_correcta, orden=a.orden)
        services.auditar(request.user, 'pregunta_duplicada', f'Pregunta {copia.id}', {'origen': original.id})
        return Response(PreguntaSerializer(copia, context={'request': request}).data, status=201)

    @action(detail=False, methods=['post'], url_path='import')
    def importar(self, request):
        archivo = request.FILES.get('file')
        if not archivo:
            raise ValidationError({'file': 'Falta el archivo.'})
        curso = Curso.objects.filter(pk=request.data.get('curso') or 0).first()
        if not curso:
            raise ValidationError({'curso': 'Curso inválido.'})
        self.exigir_gestion(curso)

        creadas, errores = 0, []
        for numero, fila in enumerate(_filas_archivo(archivo), start=2):
            if not any(fila.values()):
                continue
            try:
                enunciado = fila.get('enunciado', '')
                if not enunciado:
                    raise ValueError('Falta el enunciado.')
                tipo = (fila.get('tipo') or 'multiple').lower()
                if tipo not in ('multiple', 'vf'):
                    raise ValueError(f"Tipo inválido '{tipo}' (multiple o vf).")
                modulo = _resolver_modulo(curso, fila.get('modulo_codigo', ''))
                letras = [l for l in 'ABCDEF']
                textos = {l: fila.get(l.lower(), '') for l in letras}
                if tipo == 'vf' and not textos['A'] and not textos['B']:
                    textos['A'], textos['B'] = 'Verdadero', 'Falso'
                alternativas = [(l, textos[l]) for l in letras if textos[l]]
                correcta = (fila.get('correcta') or '').strip().upper()
                if len(alternativas) < 2:
                    raise ValueError('Se requieren al menos 2 alternativas.')
                if tipo == 'vf' and len(alternativas) != 2:
                    raise ValueError('Verdadero/Falso requiere exactamente 2 alternativas.')
                if correcta not in [l for l, _ in alternativas]:
                    raise ValueError('La columna correcta debe ser la letra de una alternativa existente.')
                with transaction.atomic():
                    p = Pregunta.objects.create(
                        curso=curso, modulo=modulo, tipo=tipo, enunciado=enunciado,
                        explicacion=fila.get('explicacion', ''), autor=request.user)
                    for i, (letra, texto) in enumerate(alternativas):
                        Alternativa.objects.create(pregunta=p, texto=texto, es_correcta=letra == correcta,
                                                   orden=i)
                creadas += 1
            except ValueError as e:
                errores.append({'fila': numero, 'error': str(e)})
        services.auditar(request.user, 'preguntas_importadas', curso.titulo,
                         {'curso': curso.id, 'creadas': creadas, 'errores': len(errores)})
        return Response({'creadas': creadas, 'errores': errores})


# --------------------------------------------------------------------------
# Evaluaciones
# --------------------------------------------------------------------------

class EvaluacionGestionViewSet(GestionBase, viewsets.ModelViewSet):
    queryset = Evaluacion.objects.select_related('curso')
    serializer_class = EvaluacionSerializer

    def filtrar(self, qs, params):
        if params.get('curso'):
            qs = qs.filter(curso_id=params['curso'])
        return qs

    def perform_create(self, serializer):
        ev = serializer.save()
        services.auditar(self.request.user, 'evaluacion_creada', ev.titulo, {'curso': ev.curso_id})

    def perform_update(self, serializer):
        ev = serializer.save()
        services.auditar(self.request.user, 'evaluacion_editada', ev.titulo,
                         {'curso': ev.curso_id, 'preguntas': ev.preguntas.count()})

    @action(detail=True, methods=['post'])
    def random(self, request, pk=None):
        """Arma la evaluación con n preguntas activas al azar por módulo."""
        ev = self.get_object()
        por_modulo = request.data.get('por_modulo')
        if not isinstance(por_modulo, dict) or not por_modulo:
            raise ValidationError({'por_modulo': 'Debes indicar {"<modulo_id>": n}.'})
        elegidas = []
        for modulo_id, n in por_modulo.items():
            try:
                n = int(n)
                modulo_id = int(modulo_id)
            except (TypeError, ValueError):
                raise ValidationError({'por_modulo': 'Valores inválidos.'})
            candidatas = list(Pregunta.objects.filter(curso=ev.curso, modulo_id=modulo_id, activa=True))
            if n > len(candidatas):
                raise ValidationError(
                    {'por_modulo': f'El módulo {modulo_id} solo tiene {len(candidatas)} preguntas activas.'})
            elegidas.extend(random.sample(candidatas, n))
        EvaluacionSerializer.asignar_preguntas(ev, elegidas)
        services.auditar(request.user, 'evaluacion_aleatoria', ev.titulo,
                         {'curso': ev.curso_id, 'preguntas': len(elegidas)})
        return Response(EvaluacionSerializer(ev, context={'request': request}).data)


# --------------------------------------------------------------------------
# Inscripciones (asistencia)
# --------------------------------------------------------------------------

class InscripcionGestionViewSet(GestionBase, mixins.ListModelMixin, mixins.CreateModelMixin,
                                mixins.UpdateModelMixin, mixins.DestroyModelMixin,
                                viewsets.GenericViewSet):
    queryset = Inscripcion.objects.select_related('curso', 'usuario')
    serializer_class = InscripcionSerializer

    def filtrar(self, qs, params):
        if params.get('curso'):
            qs = qs.filter(curso_id=params['curso'])
        return qs

    def perform_create(self, serializer):
        insc = serializer.save()
        services.auditar(self.request.user, 'inscripcion_creada', f'{insc.usuario} en {insc.curso}',
                         {'curso': insc.curso_id, 'usuario': insc.usuario_id})

    def perform_update(self, serializer):
        if serializer.validated_data.get('asistio_presencial') and not (
                serializer.validated_data.get('fecha_asistencia') or serializer.instance.fecha_asistencia):
            serializer.validated_data['fecha_asistencia'] = date.today()
        antes = serializer.instance.fecha_limite
        insc = serializer.save()
        services.auditar(self.request.user, 'asistencia_actualizada', f'{insc.usuario} en {insc.curso}',
                         {'curso': insc.curso_id, 'usuario': insc.usuario_id,
                          'asistio_presencial': insc.asistio_presencial,
                          'fecha_asistencia': str(insc.fecha_asistencia or '')})
        if insc.fecha_limite != antes:
            services.auditar(self.request.user, 'plazo_actualizado', f'{insc.usuario} en {insc.curso}',
                             {'curso': insc.curso_id, 'usuario': insc.usuario_id,
                              'fecha_limite_anterior': str(antes or ''),
                              'fecha_limite': str(insc.fecha_limite or '')})

    def perform_destroy(self, instance):
        services.auditar(self.request.user, 'inscripcion_eliminada', f'{instance.usuario} en {instance.curso}',
                         {'curso': instance.curso_id, 'usuario': instance.usuario_id})
        instance.delete()
