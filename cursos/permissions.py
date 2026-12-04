from rest_framework.permissions import BasePermission, IsAuthenticated

from bomberos.permissions import groups_required, module_required

GRUPOS = {
    'alumno': 'cursos_alumno',
    'profesor': 'cursos_profesor',
    'admin': 'cursos_admin',
}

# Base de todas las vistas del LMS: autenticado + módulo 'cursos' activo en el tenant.
BASE_PERMISSIONS = [IsAuthenticated, module_required('cursos')]


def roles_de(user):
    """
    Devuelve los roles del usuario dentro de ['alumno', 'profesor', 'admin'].
    is_superuser cuenta como admin. Quien no tiene ningún grupo cursos_*
    se trata como alumno (puede estar inscrito igualmente).
    """
    if not user or not user.is_authenticated:
        return []
    nombres = {g.name for g in user.groups.all()}
    roles = [rol for rol, grupo in GRUPOS.items() if grupo in nombres]
    if user.is_superuser and 'admin' not in roles:
        roles.append('admin')
    if not roles:
        roles = ['alumno']
    # Orden estable: alumno, profesor, admin
    return [r for r in GRUPOS if r in roles]


def es_admin(user):
    return 'admin' in roles_de(user)


def es_profesor_o_admin(user):
    roles = roles_de(user)
    return 'profesor' in roles or 'admin' in roles


def puede_gestionar_curso(user, curso):
    """Admin, o profesor asignado al curso."""
    if es_admin(user):
        return True
    return 'profesor' in roles_de(user) and curso.profesores.filter(pk=user.pk).exists()


# groups_required('cursos_admin') se reutiliza; se suma superuser.
_AdminPorGrupo = groups_required('cursos_admin')


class IsCursosAdmin(_AdminPorGrupo):
    def has_permission(self, request, view) -> bool:
        user = request.user
        if user and user.is_authenticated and user.is_superuser:
            return True
        return super().has_permission(request, view)


_ProfesorPorGrupo = groups_required('cursos_profesor', 'cursos_admin')


class IsProfesorOAdmin(_ProfesorPorGrupo):
    def has_permission(self, request, view) -> bool:
        user = request.user
        if user and user.is_authenticated and user.is_superuser:
            return True
        return super().has_permission(request, view)


class PuedeGestionarCurso(BasePermission):
    """
    Object-level: el usuario es admin o está en curso.profesores.
    La vista debe implementar ``curso_de(obj)``.
    """

    def has_object_permission(self, request, view, obj) -> bool:
        curso = view.curso_de(obj)
        return puede_gestionar_curso(request.user, curso)
