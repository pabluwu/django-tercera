from django.contrib import admin

from .models import (
    Alternativa, AvanceLeccion, Curso, CursoModulo, Evaluacion, EvaluacionPregunta, Inscripcion,
    Intento, IntentoExtra, Leccion, MensajeCurso, PreferenciaVista, Pregunta, ProgresoVideo,
    RecordatorioEnviado, RegistroAuditoria, Respuesta,
)


class CursoModuloInline(admin.TabularInline):
    model = CursoModulo
    extra = 0


class LeccionInline(admin.TabularInline):
    model = Leccion
    extra = 0


class AlternativaInline(admin.TabularInline):
    model = Alternativa
    extra = 0


class EvaluacionPreguntaInline(admin.TabularInline):
    model = EvaluacionPregunta
    extra = 0
    raw_id_fields = ("pregunta",)


class RespuestaInline(admin.TabularInline):
    model = Respuesta
    extra = 0
    can_delete = False


@admin.register(Curso)
class CursoAdmin(admin.ModelAdmin):
    list_display = ('titulo', 'estado', 'creado_en')
    list_filter = ('estado',)
    search_fields = ('titulo',)
    filter_horizontal = ('profesores',)
    inlines = [CursoModuloInline]


@admin.register(CursoModulo)
class CursoModuloAdmin(admin.ModelAdmin):
    list_display = ('curso', 'orden', 'codigo', 'titulo')
    list_filter = ('curso',)
    inlines = [LeccionInline]


@admin.register(Leccion)
class LeccionAdmin(admin.ModelAdmin):
    list_display = ('titulo', 'modulo', 'orden', 'tipo', 'duracion_min', 'publicada')
    list_filter = ('tipo', 'publicada', 'modulo__curso')
    search_fields = ('titulo',)


@admin.register(Inscripcion)
class InscripcionAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'curso', 'fecha', 'asistio_presencial', 'fecha_asistencia')
    list_filter = ('curso', 'asistio_presencial')


@admin.register(AvanceLeccion)
class AvanceLeccionAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'leccion', 'completado_en')
    list_filter = ('leccion__modulo__curso',)


@admin.register(Pregunta)
class PreguntaAdmin(admin.ModelAdmin):
    list_display = ('enunciado', 'curso', 'modulo', 'tipo', 'activa')
    list_filter = ('curso', 'tipo', 'activa')
    search_fields = ('enunciado',)
    inlines = [AlternativaInline]


@admin.register(Evaluacion)
class EvaluacionAdmin(admin.ModelAdmin):
    list_display = ('titulo', 'curso', 'nota_minima_pct', 'intentos_max')
    inlines = [EvaluacionPreguntaInline]


@admin.register(Intento)
class IntentoAdmin(admin.ModelAdmin):
    list_display = ('id', 'usuario', 'evaluacion', 'enviado_en', 'porcentaje', 'aprobado', 'anulado')
    list_filter = ('aprobado', 'anulado', 'evaluacion')
    inlines = [RespuestaInline]


@admin.register(IntentoExtra)
class IntentoExtraAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'evaluacion', 'otorgado_por', 'fecha')


@admin.register(PreferenciaVista)
class PreferenciaVistaAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'vista_activa')


@admin.register(RegistroAuditoria)
class RegistroAuditoriaAdmin(admin.ModelAdmin):
    list_display = ('fecha', 'usuario', 'accion', 'objeto')
    list_filter = ('accion',)


@admin.register(ProgresoVideo)
class ProgresoVideoAdmin(admin.ModelAdmin):
    list_display = ('usuario', 'leccion', 'segundos_max', 'duracion', 'actualizado')
    raw_id_fields = ('usuario', 'leccion')


@admin.register(MensajeCurso)
class MensajeCursoAdmin(admin.ModelAdmin):
    list_display = ('fecha', 'curso', 'asunto', 'filtro', 'enviados', 'autor')
    raw_id_fields = ('autor', 'destinatarios')


@admin.register(RecordatorioEnviado)
class RecordatorioEnviadoAdmin(admin.ModelAdmin):
    list_display = ('fecha', 'inscripcion', 'fecha_limite', 'dias')
    raw_id_fields = ('inscripcion',)
