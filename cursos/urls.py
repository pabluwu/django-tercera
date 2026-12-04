from django.urls import path
from rest_framework.routers import DefaultRouter

from .views.admin import (
    AuditoriaAdminViewSet, InscripcionAdminViewSet, IntentoAdminViewSet, ReporteAdminViewSet,
    UsuarioAdminViewSet,
)
from .views.alumno import (
    CursoAlumnoViewSet, ExamenAlumnoViewSet, IntentoAlumnoViewSet, LeccionAlumnoViewSet,
)
from .views.gestion import (
    CursoGestionViewSet, EvaluacionGestionViewSet, InscripcionGestionViewSet,
    LeccionGestionViewSet, ModuloGestionViewSet, PreguntaGestionViewSet,
)
from .views.me import MeVistaView, MeView

router = DefaultRouter()
# Alumno
router.register(r'courses', CursoAlumnoViewSet, basename='alumno-courses')
router.register(r'lessons', LeccionAlumnoViewSet, basename='alumno-lessons')
router.register(r'exams', ExamenAlumnoViewSet, basename='alumno-exams')
router.register(r'attempts', IntentoAlumnoViewSet, basename='alumno-attempts')
# Gestión (profesor / admin)
router.register(r'manage/courses', CursoGestionViewSet, basename='manage-courses')
router.register(r'manage/modules', ModuloGestionViewSet, basename='manage-modules')
router.register(r'manage/lessons', LeccionGestionViewSet, basename='manage-lessons')
router.register(r'manage/questions', PreguntaGestionViewSet, basename='manage-questions')
router.register(r'manage/exams', EvaluacionGestionViewSet, basename='manage-exams')
router.register(r'manage/enrollments', InscripcionGestionViewSet, basename='manage-enrollments')
# Admin
router.register(r'admin/users', UsuarioAdminViewSet, basename='admin-users')
router.register(r'admin/enrollments', InscripcionAdminViewSet, basename='admin-enrollments')
router.register(r'admin/attempts', IntentoAdminViewSet, basename='admin-attempts')
router.register(r'admin/reports', ReporteAdminViewSet, basename='admin-reports')
router.register(r'admin/audit', AuditoriaAdminViewSet, basename='admin-audit')

urlpatterns = [
    path('me/', MeView.as_view(), name='cursos-me'),
    path('me/view/', MeVistaView.as_view(), name='cursos-me-view'),
] + router.urls
