from rest_framework import viewsets, permissions
from bomberos.models import UserProfile
from ..permissions import PuedeGestionarUsuarios
from ..serializers.user import UserProfileSerializer

class UserProfileViewSet(viewsets.ModelViewSet):
    queryset = UserProfile.objects.all()
    serializer_class = UserProfileSerializer

    def get_permissions(self):
        # Lectura para cualquier autenticado; escritura solo quien gestiona usuarios
        if self.action in ('create', 'update', 'partial_update', 'destroy'):
            return [permissions.IsAuthenticated(), PuedeGestionarUsuarios()]
        return [permissions.IsAuthenticated()]
