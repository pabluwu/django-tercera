from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import services
from ..models import PreferenciaVista
from ..permissions import BASE_PERMISSIONS, roles_de


def _payload(user):
    return {
        'id': user.id,
        'nombre': services.nombre_de(user),
        'rut': services.rut_de(user),
        'roles': roles_de(user),
        'vista_activa': services.vista_activa(user),
    }


class MeView(APIView):
    permission_classes = BASE_PERMISSIONS

    def get(self, request):
        return Response(_payload(request.user))


class MeVistaView(APIView):
    permission_classes = BASE_PERMISSIONS

    def patch(self, request):
        vista = request.data.get('vista')
        if vista not in roles_de(request.user):
            raise ValidationError({'detail': 'No tienes ese rol.'})
        PreferenciaVista.objects.update_or_create(usuario=request.user, defaults={'vista_activa': vista})
        return Response(_payload(request.user))
