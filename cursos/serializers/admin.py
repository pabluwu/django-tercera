from rest_framework import serializers


class RolesUsuarioSerializer(serializers.Serializer):
    roles = serializers.ListField(child=serializers.ChoiceField(choices=['alumno', 'profesor', 'admin']),
                                  required=False)
    is_active = serializers.BooleanField(required=False)


class InscripcionMasivaSerializer(serializers.Serializer):
    curso = serializers.IntegerField()
    usuario_ids = serializers.ListField(child=serializers.IntegerField(), required=False)
    cia = serializers.CharField(required=False, allow_blank=False)
    todos = serializers.BooleanField(required=False, default=False)


class OtorgarIntentoSerializer(serializers.Serializer):
    usuario = serializers.IntegerField()
    evaluacion = serializers.IntegerField()
    motivo = serializers.CharField(required=False, allow_blank=True, default='')


class AnularIntentoSerializer(serializers.Serializer):
    motivo = serializers.CharField(required=False, allow_blank=True, default='')
