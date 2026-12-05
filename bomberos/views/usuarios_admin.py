import logging

from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import UserProfile
from ..permissions import PuedeGestionarUsuarios
from ..serializers.usuarios_admin import UsuarioGestionSerializer, grupos_asignables
from ..utils import send_password_reset_email

logger = logging.getLogger(__name__)


class UsuarioGestionViewSet(viewsets.ModelViewSet):
    """Gestión de usuarios del tenant para Director, Ayudante, Secretario y Capitán."""
    serializer_class = UsuarioGestionSerializer
    permission_classes = [IsAuthenticated, PuedeGestionarUsuarios]
    # La baja es desactivar (set_activo), no borrar
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']

    def get_queryset(self):
        qs = UserProfile.objects.select_related('user').prefetch_related('user__groups')
        tenant = getattr(getattr(self.request.user, 'bombero', None), 'tenant', None)
        # Sin tenant no se expone nada, para no filtrar usuarios de otras compañías
        qs = qs.filter(tenant=tenant) if tenant else qs.none()

        params = self.request.query_params
        for termino in params.get('search', '').split():
            qs = qs.filter(
                Q(rut__icontains=termino) | Q(nombres__icontains=termino)
                | Q(apellido_paterno__icontains=termino) | Q(apellido_materno__icontains=termino)
                | Q(user__email__icontains=termino))
        activo = params.get('activo', '').lower()
        if activo in ('true', 'false'):
            qs = qs.filter(user__is_active=(activo == 'true'))
        return qs.order_by('apellido_paterno', 'nombres', 'id')

    def _enviar_reset(self, user):
        """Devuelve True si el correo se envió; registra el error si falla."""
        try:
            send_password_reset_email(user)
            return True
        except Exception:
            logger.exception("Error enviando correo de definición de contraseña")
            return False

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        perfil = serializer.save()
        enviado = self._enviar_reset(perfil.user)
        data = self.get_serializer(perfil).data
        data['email_enviado'] = enviado
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'])
    def grupos(self, request):
        """Grupos que se pueden asignar a un usuario."""
        return Response(list(grupos_asignables().values_list('name', flat=True)))

    @action(detail=True, methods=['post'], url_path='set-activo')
    def set_activo(self, request, pk=None):
        perfil = self.get_object()
        user = perfil.user
        activo = request.data.get('activo')
        if not isinstance(activo, bool):
            return Response({'detail': 'Indica activo (true/false).'}, status=status.HTTP_400_BAD_REQUEST)
        if not activo:
            if user.pk == request.user.pk:
                return Response({'detail': 'No puedes desactivarte a ti mismo.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if user.is_superuser:
                return Response({'detail': 'No se puede desactivar a un superusuario.'},
                                status=status.HTTP_400_BAD_REQUEST)
        user.is_active = activo
        user.save(update_fields=['is_active'])
        return Response(self.get_serializer(perfil).data)

    @action(detail=True, methods=['post'], url_path='enviar-reset')
    def enviar_reset(self, request, pk=None):
        perfil = self.get_object()
        user = perfil.user
        if not user.is_active:
            return Response({'detail': 'El usuario está inactivo.'}, status=status.HTTP_400_BAD_REQUEST)
        if not user.email:
            return Response({'detail': 'El usuario no tiene email registrado.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not self._enviar_reset(user):
            return Response({'detail': 'No se pudo enviar el correo.'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'detail': 'Se envió el correo para definir la contraseña.'})
