from rest_framework import serializers


class EnviarIntentoSerializer(serializers.Serializer):
    # {"<pregunta_id>": <alternativa_id>}; la validez se comprueba en el servicio.
    respuestas = serializers.DictField()


def url_absoluta(request, campo):
    """URL absoluta de un FileField/ImageField, o None si está vacío."""
    if not campo:
        return None
    try:
        return request.build_absolute_uri(campo.url)
    except ValueError:
        return None
