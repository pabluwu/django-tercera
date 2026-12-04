from django.contrib.auth.models import User
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from ..models import (
    Alternativa, Curso, CursoModulo, Evaluacion, EvaluacionPregunta, Inscripcion,
    Leccion, Pregunta,
)
from ..permissions import es_admin, puede_gestionar_curso
from ..services import nombre_de


def _exigir_gestion(request, curso):
    if not puede_gestionar_curso(request.user, curso):
        raise PermissionDenied('No puedes gestionar este curso.')


class LeccionGestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Leccion
        fields = ['id', 'modulo', 'orden', 'titulo', 'descripcion', 'tipo', 'video_url',
                  'archivo', 'duracion_min', 'publicada']

    def validate_modulo(self, modulo):
        _exigir_gestion(self.context['request'], modulo.curso)
        return modulo


class ModuloGestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CursoModulo
        fields = ['id', 'curso', 'orden', 'codigo', 'titulo', 'descripcion']

    def validate_curso(self, curso):
        _exigir_gestion(self.context['request'], curso)
        return curso


class ModuloConLeccionesSerializer(ModuloGestionSerializer):
    lecciones = LeccionGestionSerializer(many=True, read_only=True)

    class Meta(ModuloGestionSerializer.Meta):
        fields = ModuloGestionSerializer.Meta.fields + ['lecciones']


class CursoGestionSerializer(serializers.ModelSerializer):
    profesores = serializers.PrimaryKeyRelatedField(many=True, queryset=User.objects.all(), required=False)
    profesores_detalle = serializers.SerializerMethodField()
    num_alumnos = serializers.SerializerMethodField()
    num_lecciones = serializers.SerializerMethodField()

    class Meta:
        model = Curso
        fields = ['id', 'titulo', 'descripcion', 'imagen', 'estado', 'profesores',
                  'profesores_detalle', 'num_alumnos', 'num_lecciones', 'fecha_fin',
                  'dias_recordatorio', 'creado_en', 'actualizado_en']
        read_only_fields = ['creado_en', 'actualizado_en']

    def validate_dias_recordatorio(self, valor):
        if not isinstance(valor, list):
            raise serializers.ValidationError('Debe ser una lista de enteros.')
        limpios = []
        for d in valor:
            if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 60:
                raise serializers.ValidationError('Cada día debe ser un entero entre 0 y 60.')
            if d not in limpios:
                limpios.append(d)
        return sorted(limpios, reverse=True)

    def get_profesores_detalle(self, obj):
        return [{'id': u.id, 'nombre': nombre_de(u)} for u in obj.profesores.all()]

    def get_num_alumnos(self, obj):
        return obj.inscripciones.count()

    def get_num_lecciones(self, obj):
        return Leccion.objects.filter(modulo__curso=obj).count()

    def validate(self, attrs):
        # 'profesores' solo lo edita un admin.
        if not es_admin(self.context['request'].user):
            attrs.pop('profesores', None)
        return attrs


class CursoDetalleSerializer(CursoGestionSerializer):
    modulos = ModuloConLeccionesSerializer(many=True, read_only=True)

    class Meta(CursoGestionSerializer.Meta):
        fields = CursoGestionSerializer.Meta.fields + ['modulos']


class AlternativaSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = Alternativa
        fields = ['id', 'texto', 'es_correcta', 'orden']
        extra_kwargs = {'orden': {'required': False}}


class PreguntaSerializer(serializers.ModelSerializer):
    tipo = serializers.ChoiceField(choices=['multiple', 'vf'])
    alternativas = AlternativaSerializer(many=True)

    class Meta:
        model = Pregunta
        fields = ['id', 'curso', 'modulo', 'tipo', 'enunciado', 'explicacion', 'activa', 'alternativas']

    def validate(self, attrs):
        request = self.context['request']
        curso = attrs.get('curso') or (self.instance.curso if self.instance else None)
        _exigir_gestion(request, curso)
        modulo = attrs.get('modulo')
        if modulo and modulo.curso_id != curso.id:
            raise serializers.ValidationError({'modulo': 'El módulo no pertenece al curso.'})
        alternativas = attrs.get('alternativas')
        if alternativas is not None:
            tipo = attrs.get('tipo') or (self.instance.tipo if self.instance else 'multiple')
            minimo, maximo = (2, 2) if tipo == 'vf' else (2, 6)
            if not minimo <= len(alternativas) <= maximo:
                raise serializers.ValidationError(
                    {'alternativas': f'Debe tener entre {minimo} y {maximo} alternativas.'})
            if sum(1 for a in alternativas if a.get('es_correcta')) != 1:
                raise serializers.ValidationError(
                    {'alternativas': 'Debe haber exactamente una alternativa correcta.'})
        elif not self.instance:
            raise serializers.ValidationError({'alternativas': 'Este campo es requerido.'})
        return attrs

    def _guardar_alternativas(self, pregunta, alternativas):
        existentes = {a.id: a for a in pregunta.alternativas.all()}
        conservar = set()
        for i, datos in enumerate(alternativas):
            datos = dict(datos)
            aid = datos.pop('id', None)
            datos.setdefault('orden', i)
            if aid in existentes:
                alt = existentes[aid]
                for k, v in datos.items():
                    setattr(alt, k, v)
                alt.save()
                conservar.add(aid)
            else:
                conservar.add(Alternativa.objects.create(pregunta=pregunta, **datos).id)
        pregunta.alternativas.exclude(id__in=conservar).delete()

    @transaction.atomic
    def create(self, validated_data):
        alternativas = validated_data.pop('alternativas')
        pregunta = Pregunta.objects.create(**validated_data)
        self._guardar_alternativas(pregunta, alternativas)
        return pregunta

    @transaction.atomic
    def update(self, instance, validated_data):
        alternativas = validated_data.pop('alternativas', None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        if alternativas is not None:
            self._guardar_alternativas(instance, alternativas)
        return instance


class EvaluacionSerializer(serializers.ModelSerializer):
    preguntas = serializers.PrimaryKeyRelatedField(many=True, queryset=Pregunta.objects.all(), required=False)

    class Meta:
        model = Evaluacion
        fields = ['id', 'curso', 'titulo', 'nota_minima_pct', 'intentos_max', 'preguntas',
                  'aleatorio_preguntas', 'aleatorio_alternativas', 'requiere_lecciones',
                  'mostrar_respuestas']

    def validate(self, attrs):
        curso = attrs.get('curso') or (self.instance.curso if self.instance else None)
        _exigir_gestion(self.context['request'], curso)
        if not 1 <= attrs.get('nota_minima_pct', 70) <= 100:
            raise serializers.ValidationError({'nota_minima_pct': 'Debe estar entre 1 y 100.'})
        for p in attrs.get('preguntas', []):
            if p.curso_id != curso.id:
                raise serializers.ValidationError({'preguntas': 'Hay preguntas de otro curso.'})
        return attrs

    def to_representation(self, instance):
        datos = super().to_representation(instance)
        datos['preguntas'] = list(
            EvaluacionPregunta.objects.filter(evaluacion=instance).order_by('orden', 'id')
            .values_list('pregunta_id', flat=True)
        )
        return datos

    @staticmethod
    def asignar_preguntas(evaluacion, preguntas):
        EvaluacionPregunta.objects.filter(evaluacion=evaluacion).delete()
        EvaluacionPregunta.objects.bulk_create([
            EvaluacionPregunta(evaluacion=evaluacion, pregunta=p, orden=i)
            for i, p in enumerate(preguntas)
        ])

    @transaction.atomic
    def create(self, validated_data):
        preguntas = validated_data.pop('preguntas', [])
        evaluacion = Evaluacion.objects.create(**validated_data)
        self.asignar_preguntas(evaluacion, preguntas)
        return evaluacion

    @transaction.atomic
    def update(self, instance, validated_data):
        preguntas = validated_data.pop('preguntas', None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        if preguntas is not None:
            self.asignar_preguntas(instance, preguntas)
        return instance


class InscripcionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Inscripcion
        fields = ['id', 'curso', 'usuario', 'fecha', 'asistio_presencial', 'fecha_asistencia',
                  'fecha_limite']
        read_only_fields = ['fecha']

    def validate_curso(self, curso):
        _exigir_gestion(self.context['request'], curso)
        return curso

    def update(self, instance, validated_data):
        # Solo asistencia y plazo son editables; curso y usuario no cambian.
        validated_data = {k: v for k, v in validated_data.items()
                          if k in ('asistio_presencial', 'fecha_asistencia', 'fecha_limite')}
        return super().update(instance, validated_data)


class MensajeCursoCrearSerializer(serializers.Serializer):
    asunto = serializers.CharField(max_length=200)
    cuerpo = serializers.CharField()
    filtro = serializers.ChoiceField(choices=['todos', 'sin_terminar', 'no_aprobados', 'vencidos'],
                                     default='todos')
