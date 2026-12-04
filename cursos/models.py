from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


def dias_recordatorio_default():
    return [7, 3, 1, 0]


class Curso(models.Model):
    ESTADOS = [
        ('borrador', 'Borrador'),
        ('publicado', 'Publicado'),
        ('archivado', 'Archivado'),
    ]

    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True)
    imagen = models.ImageField(upload_to='cursos/imagenes/', null=True, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default='borrador')
    profesores = models.ManyToManyField(User, related_name='cursos_dictados', blank=True)
    # Fecha de finalización (vence al terminar ese día, hora de Chile). Null = sin plazo.
    fecha_fin = models.DateField(null=True, blank=True)
    # Días antes del vencimiento en que se envía recordatorio por correo.
    dias_recordatorio = models.JSONField(default=dias_recordatorio_default, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.titulo


# Se llama CursoModulo para no confundir con bomberos.Modulo (feature por tenant).
class CursoModulo(models.Model):
    curso = models.ForeignKey(Curso, related_name='modulos', on_delete=models.CASCADE)
    orden = models.PositiveIntegerField(default=0)
    codigo = models.CharField(max_length=10, blank=True)
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True)

    class Meta:
        ordering = ['orden', 'id']
        verbose_name = 'Módulo del curso'
        verbose_name_plural = 'Módulos del curso'

    def __str__(self):
        return f"{self.codigo} {self.titulo}".strip()


class Leccion(models.Model):
    TIPOS = [('video', 'Video'), ('presentacion', 'Presentación')]

    modulo = models.ForeignKey(CursoModulo, related_name='lecciones', on_delete=models.CASCADE)
    orden = models.PositiveIntegerField(default=0)
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True)
    tipo = models.CharField(max_length=20, choices=TIPOS, default='video')
    video_url = models.URLField(max_length=500, blank=True)
    archivo = models.FileField(upload_to='cursos/presentaciones/', null=True, blank=True)
    duracion_min = models.PositiveIntegerField(default=0)
    publicada = models.BooleanField(default=True)

    class Meta:
        ordering = ['orden', 'id']
        verbose_name = 'Lección'
        verbose_name_plural = 'Lecciones'

    def __str__(self):
        return self.titulo


class Inscripcion(models.Model):
    usuario = models.ForeignKey(User, related_name='inscripciones_cursos', on_delete=models.CASCADE)
    curso = models.ForeignKey(Curso, related_name='inscripciones', on_delete=models.CASCADE)
    fecha = models.DateTimeField(auto_now_add=True)
    asistio_presencial = models.BooleanField(default=False)
    fecha_asistencia = models.DateField(null=True, blank=True)
    # Plazo individual; si es null se usa Curso.fecha_fin.
    fecha_limite = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = ('usuario', 'curso')
        ordering = ['id']
        verbose_name = 'Inscripción'
        verbose_name_plural = 'Inscripciones'

    def __str__(self):
        return f"{self.usuario} en {self.curso}"


class AvanceLeccion(models.Model):
    usuario = models.ForeignKey(User, related_name='avances_cursos', on_delete=models.CASCADE)
    leccion = models.ForeignKey(Leccion, related_name='avances', on_delete=models.CASCADE)
    completado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('usuario', 'leccion')
        verbose_name = 'Avance de lección'
        verbose_name_plural = 'Avances de lección'


class Pregunta(models.Model):
    TIPOS = [
        ('multiple', 'Alternativas'),
        ('vf', 'Verdadero/Falso'),
        ('desarrollo', 'Desarrollo (reservado)'),
    ]

    curso = models.ForeignKey(Curso, related_name='preguntas', on_delete=models.CASCADE)
    modulo = models.ForeignKey(CursoModulo, related_name='preguntas', null=True, blank=True,
                               on_delete=models.SET_NULL)
    tipo = models.CharField(max_length=20, choices=TIPOS, default='multiple')
    enunciado = models.TextField()
    explicacion = models.TextField(blank=True)
    activa = models.BooleanField(default=True)
    autor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='preguntas_cursos')

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.enunciado[:60]


class Alternativa(models.Model):
    pregunta = models.ForeignKey(Pregunta, related_name='alternativas', on_delete=models.CASCADE)
    texto = models.TextField()
    es_correcta = models.BooleanField(default=False)
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['orden', 'id']

    def __str__(self):
        return self.texto[:60]


class Evaluacion(models.Model):
    curso = models.ForeignKey(Curso, related_name='evaluaciones', on_delete=models.CASCADE)
    titulo = models.CharField(max_length=200)
    nota_minima_pct = models.PositiveSmallIntegerField(default=70)
    intentos_max = models.PositiveSmallIntegerField(default=2)
    preguntas = models.ManyToManyField(Pregunta, through='EvaluacionPregunta',
                                       related_name='evaluaciones', blank=True)
    aleatorio_preguntas = models.BooleanField(default=True)
    aleatorio_alternativas = models.BooleanField(default=True)
    requiere_lecciones = models.BooleanField(default=True)
    mostrar_respuestas = models.BooleanField(default=True)

    class Meta:
        ordering = ['id']
        verbose_name = 'Evaluación'
        verbose_name_plural = 'Evaluaciones'

    def __str__(self):
        return self.titulo


class EvaluacionPregunta(models.Model):
    evaluacion = models.ForeignKey(Evaluacion, on_delete=models.CASCADE)
    pregunta = models.ForeignKey(Pregunta, on_delete=models.CASCADE)
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ('evaluacion', 'pregunta')
        ordering = ['orden', 'id']


class Intento(models.Model):
    usuario = models.ForeignKey(User, related_name='intentos_cursos', on_delete=models.CASCADE)
    evaluacion = models.ForeignKey(Evaluacion, related_name='intentos', on_delete=models.CASCADE)
    iniciado_en = models.DateTimeField(auto_now_add=True)
    enviado_en = models.DateTimeField(null=True, blank=True)
    correctas = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    porcentaje = models.FloatField(default=0)
    aprobado = models.BooleanField(default=False)
    # Un intento anulado por un admin no cuenta como usado.
    anulado = models.BooleanField(default=False)
    # Preguntas y alternativas (con ids, sin es_correcta) tal como las vio el alumno.
    snapshot = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['id']


class Respuesta(models.Model):
    intento = models.ForeignKey(Intento, related_name='respuestas', on_delete=models.CASCADE)
    pregunta = models.ForeignKey(Pregunta, null=True, on_delete=models.SET_NULL, related_name='respuestas')
    alternativa = models.ForeignKey(Alternativa, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')
    es_correcta = models.BooleanField(default=False)


class IntentoExtra(models.Model):
    usuario = models.ForeignKey(User, related_name='intentos_extra_cursos', on_delete=models.CASCADE)
    evaluacion = models.ForeignKey(Evaluacion, related_name='intentos_extra', on_delete=models.CASCADE)
    otorgado_por = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    motivo = models.TextField(blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'Intentos extra'


class PreferenciaVista(models.Model):
    VISTAS = [('alumno', 'Alumno'), ('profesor', 'Profesor'), ('admin', 'Admin')]

    usuario = models.OneToOneField(User, related_name='preferencia_vista_cursos', on_delete=models.CASCADE)
    vista_activa = models.CharField(max_length=20, choices=VISTAS, default='alumno')


class RegistroAuditoria(models.Model):
    usuario = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    accion = models.CharField(max_length=60)
    objeto = models.CharField(max_length=200, blank=True)
    detalle = models.JSONField(default=dict, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Registro de auditoría'
        verbose_name_plural = 'Registros de auditoría'


class ProgresoVideo(models.Model):
    """Segundo máximo alcanzado por el alumno en un video (para impedir adelantar)."""
    usuario = models.ForeignKey(User, related_name='progresos_video_cursos', on_delete=models.CASCADE)
    leccion = models.ForeignKey(Leccion, related_name='progresos_video', on_delete=models.CASCADE)
    segundos_max = models.FloatField(default=0)
    duracion = models.FloatField(default=0)
    # Sin auto_now: el servicio lo maneja para descontar la tolerancia usada.
    actualizado = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('usuario', 'leccion')
        verbose_name = 'Progreso de video'
        verbose_name_plural = 'Progresos de video'


class MensajeCurso(models.Model):
    FILTROS = [
        ('todos', 'Todos'),
        ('sin_terminar', 'Con lecciones incompletas'),
        ('no_aprobados', 'No aprobados'),
        ('vencidos', 'Plazo vencido'),
    ]

    curso = models.ForeignKey(Curso, related_name='mensajes', on_delete=models.CASCADE)
    autor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    asunto = models.CharField(max_length=200)
    cuerpo = models.TextField()
    filtro = models.CharField(max_length=20, choices=FILTROS, default='todos')
    enviados = models.PositiveIntegerField(default=0)
    fecha = models.DateTimeField(auto_now_add=True)
    # Quiénes deben ver el aviso dentro del curso (según el filtro al enviarlo).
    destinatarios = models.ManyToManyField(User, related_name='mensajes_cursos', blank=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Mensaje del curso'
        verbose_name_plural = 'Mensajes del curso'

    def __str__(self):
        return self.asunto


class RecordatorioEnviado(models.Model):
    inscripcion = models.ForeignKey(Inscripcion, related_name='recordatorios', on_delete=models.CASCADE)
    fecha_limite = models.DateField()
    dias = models.PositiveSmallIntegerField()
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('inscripcion', 'fecha_limite', 'dias')
        verbose_name = 'Recordatorio enviado'
        verbose_name_plural = 'Recordatorios enviados'
