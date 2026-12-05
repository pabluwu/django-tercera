from django.contrib.auth.models import Group, User
from django.db import transaction
from rest_framework import serializers

from ..models import UserProfile

# Los grupos del LMS de cursos se administran desde su propio panel
PREFIJO_GRUPOS_EXCLUIDOS = 'cursos_'


def grupos_asignables():
    """Grupos que se pueden asignar desde la gestión de usuarios."""
    return Group.objects.exclude(name__istartswith=PREFIJO_GRUPOS_EXCLUIDOS).order_by('name')


class UsuarioGestionSerializer(serializers.ModelSerializer):
    # write_only: viven en User; to_representation los agrega a la salida
    email = serializers.EmailField(write_only=True)
    grupos = serializers.ListField(child=serializers.CharField(), required=False, write_only=True)
    user_id = serializers.IntegerField(read_only=True)
    is_active = serializers.BooleanField(source='user.is_active', read_only=True)

    class Meta:
        model = UserProfile
        fields = [
            'id', 'user_id', 'is_active', 'email', 'grupos',
            'rut', 'nombres', 'apellido_paterno', 'apellido_materno', 'cargo',
            'registro', 'registro_cia', 'codigo_llamado', 'telefono',
            'fecha_ingreso', 'is_conductor',
        ]
        read_only_fields = ['id']
        extra_kwargs = {
            'nombres': {'required': True, 'allow_blank': False},
            'apellido_paterno': {'required': True, 'allow_blank': False},
            'fecha_ingreso': {'required': False, 'allow_null': True},
            'telefono': {'required': False, 'allow_null': True},
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['email'] = instance.user.email
        data['grupos'] = sorted(
            g.name for g in instance.user.groups.all()
            if not g.name.lower().startswith(PREFIJO_GRUPOS_EXCLUIDOS)
        )
        return data

    def validate_rut(self, value):
        value = value.strip()
        existentes = UserProfile.objects.filter(rut=value)
        usuarios = User.objects.filter(username=value)
        if self.instance:
            existentes = existentes.exclude(pk=self.instance.pk)
            usuarios = usuarios.exclude(pk=self.instance.user_id)
        if existentes.exists() or usuarios.exists():
            raise serializers.ValidationError("Ya existe un usuario con ese RUT.")
        return value

    def validate_email(self, value):
        value = value.strip()
        existentes = User.objects.filter(email__iexact=value)
        if self.instance:
            existentes = existentes.exclude(pk=self.instance.user_id)
        if existentes.exists():
            raise serializers.ValidationError("Ya existe un usuario con ese email.")
        return value

    def validate_grupos(self, value):
        validos = set(grupos_asignables().values_list('name', flat=True))
        invalidos = sorted(set(value) - validos)
        if invalidos:
            raise serializers.ValidationError(f"Grupos no permitidos: {', '.join(invalidos)}.")
        return value

    @staticmethod
    def _last_name(datos, instance=None):
        paterno = datos.get('apellido_paterno', getattr(instance, 'apellido_paterno', ''))
        materno = datos.get('apellido_materno', getattr(instance, 'apellido_materno', ''))
        return ' '.join(p for p in [paterno, materno] if p).strip()

    @transaction.atomic
    def create(self, validated_data):
        email = validated_data.pop('email')
        grupos = validated_data.pop('grupos', [])
        rut = validated_data['rut']

        user = User.objects.create_user(
            username=rut,
            email=email,
            first_name=validated_data.get('nombres', ''),
            last_name=self._last_name(validated_data),
        )
        # Sin contraseña usable: la define desde el email de restablecimiento
        user.set_unusable_password()
        user.save(update_fields=['password'])

        perfil = UserProfile.objects.create(
            user=user,
            tenant=self.context['request'].user.bombero.tenant,
            **validated_data,
        )
        user.groups.set(Group.objects.filter(name__in=grupos))
        return perfil

    @transaction.atomic
    def update(self, instance, validated_data):
        email = validated_data.pop('email', None)
        grupos = validated_data.pop('grupos', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        user = instance.user
        if email is not None:
            user.email = email
        user.first_name = instance.nombres
        user.last_name = self._last_name({}, instance)
        user.username = instance.rut
        user.save()

        if grupos is not None:
            # Solo se reemplazan los grupos asignables; los cursos_* se conservan
            user.groups.remove(*grupos_asignables())
            user.groups.add(*Group.objects.filter(name__in=grupos))
        return instance
