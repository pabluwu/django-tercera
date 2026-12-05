import logging
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from bomberos.utils import send_password_reset_email
from bomberos.serializers.auth import (
    RutTokenObtainPairSerializer,
    PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer,
)

logger = logging.getLogger(__name__)


class RutTokenObtainPairView(TokenObtainPairView):
    serializer_class = RutTokenObtainPairSerializer


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.user

        # Usuario desactivado: no se envía nada y se responde igual que en el caso normal
        if not user.is_active:
            return Response(
                {"detail": "Si el email existe, se envió un link para restablecer la contraseña."},
                status=status.HTTP_200_OK,
            )

        try:
            send_password_reset_email(user, request.data.get('app'))
        except Exception as e:
            logger.exception("Error enviando correo de restablecimiento")
            return Response(
                {"detail": "No se pudo enviar el correo de restablecimiento.", "error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {"detail": "Si el email existe, se envió un link para restablecer la contraseña."},
            status=status.HTTP_200_OK,
        )


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.user
        new_password = serializer.validated_password
        user.set_password(new_password)
        user.save()

        return Response({"detail": "Contraseña actualizada correctamente."})
