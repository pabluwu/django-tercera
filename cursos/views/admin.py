from django.contrib.auth.models import Group, User
from django.db.models import Q
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from .. import services
from ..models import Curso, Evaluacion, Inscripcion, Intento, IntentoExtra, RegistroAuditoria
from ..permissions import BASE_PERMISSIONS, GRUPOS, IsCursosAdmin, roles_de
from ..serializers.admin import (
    AnularIntentoSerializer, InscripcionMasivaSerializer, OtorgarIntentoSerializer,
    RolesUsuarioSerializer,
)

ADMIN_PERMISSIONS = BASE_PERMISSIONS + [IsCursosAdmin]


def _perfiles_del_tenant(request):
    """Usuarios con perfil dentro del tenant del admin que consulta."""
    qs = User.objects.filter(bombero__isnull=False).select_related('bombero').prefetch_related('groups')
    tenant = getattr(getattr(request.user, 'bombero', None), 'tenant', None)
    if tenant:
        qs = qs.filter(bombero__tenant=tenant)
    return qs


def _usuario_dict(u):
    p = u.bombero
    return {
        'id': u.id,
        'nombre': services.nombre_de(u),
        'rut': p.rut,
        'email': u.email,
        'cia': p.cia,
        'is_active': u.is_active,
        'roles': roles_de(u),
    }


class UsuarioAdminViewSet(viewsets.ViewSet):
    permission_classes = ADMIN_PERMISSIONS
    lookup_value_regex = r'\d+'

    def list(self, request):
        qs = _perfiles_del_tenant(request)
        for termino in request.query_params.get('search', '').split():
            qs = qs.filter(
                Q(bombero__nombres__icontains=termino) | Q(bombero__apellido_paterno__icontains=termino)
                | Q(bombero__apellido_materno__icontains=termino) | Q(bombero__rut__icontains=termino)
                | Q(username__icontains=termino) | Q(email__icontains=termino))
        rol = request.query_params.get('rol')
        if rol in GRUPOS:
            filtro = Q(groups__name=GRUPOS[rol])
            if rol == 'admin':
                filtro |= Q(is_superuser=True)
            qs = qs.filter(filtro).distinct()
        qs = qs.order_by('bombero__apellido_paterno', 'bombero__nombres', 'id')
        return Response([_usuario_dict(u) for u in qs])

    def partial_update(self, request, pk=None):
        usuario = _perfiles_del_tenant(request).filter(pk=pk).first()
        if not usuario:
            raise NotFound('Usuario no encontrado.')
        ser = RolesUsuarioSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        datos = ser.validated_data
        if 'roles' in datos:
            deseados = set(datos['roles'])
            for rol, nombre in GRUPOS.items():
                grupo, _ = Group.objects.get_or_create(name=nombre)
                if rol in deseados:
                    usuario.groups.add(grupo)
                else:
                    usuario.groups.remove(grupo)
        if 'is_active' in datos:
            if usuario.pk == request.user.pk and not datos['is_active']:
                raise ValidationError({'detail': 'No puedes desactivarte a ti mismo.'})
            usuario.is_active = datos['is_active']
            usuario.save(update_fields=['is_active'])
        services.auditar(request.user, 'usuario_actualizado', services.nombre_de(usuario),
                         {'usuario': usuario.id, **{k: v for k, v in datos.items()}})
        usuario = _perfiles_del_tenant(request).get(pk=pk)
        return Response(_usuario_dict(usuario))


class InscripcionAdminViewSet(viewsets.ViewSet):
    permission_classes = ADMIN_PERMISSIONS

    @action(detail=False, methods=['post'])
    def bulk(self, request):
        ser = InscripcionMasivaSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        curso = Curso.objects.filter(pk=d['curso']).first()
        if not curso:
            raise ValidationError({'curso': 'Curso inválido.'})
        if not (d.get('usuario_ids') or d.get('cia') or d.get('todos')):
            raise ValidationError({'detail': 'Indica usuario_ids, cia o todos.'})

        usuarios = _perfiles_del_tenant(request).filter(is_active=True)
        if not d.get('todos'):
            filtro = Q()
            if d.get('usuario_ids'):
                filtro |= Q(pk__in=d['usuario_ids'])
            if d.get('cia'):
                filtro |= Q(bombero__cia=d['cia'])
            usuarios = usuarios.filter(filtro)

        creadas = existentes = 0
        for u in usuarios:
            _, creada = Inscripcion.objects.get_or_create(usuario=u, curso=curso)
            if creada:
                creadas += 1
            else:
                existentes += 1
        services.auditar(request.user, 'inscripcion_masiva', curso.titulo,
                         {'curso': curso.id, 'creadas': creadas, 'existentes': existentes})
        return Response({'creadas': creadas, 'existentes': existentes})


def _intento_dict(i):
    return {
        'id': i.id,
        'usuario_id': i.usuario_id,
        'usuario_nombre': services.nombre_de(i.usuario),
        'evaluacion_id': i.evaluacion_id,
        'evaluacion_titulo': i.evaluacion.titulo,
        'iniciado_en': i.iniciado_en,
        'enviado_en': i.enviado_en,
        'porcentaje': i.porcentaje,
        'aprobado': i.aprobado,
        'anulado': i.anulado,
    }


class IntentoAdminViewSet(viewsets.ViewSet):
    permission_classes = ADMIN_PERMISSIONS
    lookup_value_regex = r'\d+'

    def list(self, request):
        qs = Intento.objects.select_related('usuario__bombero', 'evaluacion').order_by('-id')
        if request.query_params.get('curso'):
            qs = qs.filter(evaluacion__curso_id=request.query_params['curso'])
        if request.query_params.get('usuario'):
            qs = qs.filter(usuario_id=request.query_params['usuario'])
        return Response([_intento_dict(i) for i in qs])

    @action(detail=False, methods=['post'])
    def grant(self, request):
        ser = OtorgarIntentoSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        usuario = User.objects.filter(pk=d['usuario']).first()
        evaluacion = Evaluacion.objects.filter(pk=d['evaluacion']).first()
        if not usuario or not evaluacion:
            raise ValidationError({'detail': 'Usuario o evaluación inválidos.'})
        extra = IntentoExtra.objects.create(usuario=usuario, evaluacion=evaluacion,
                                            otorgado_por=request.user, motivo=d['motivo'])
        services.auditar(request.user, 'intento_extra_otorgado', services.nombre_de(usuario),
                         {'usuario': usuario.id, 'evaluacion': evaluacion.id, 'motivo': d['motivo']})
        return Response({'id': extra.id, 'usuario': usuario.id, 'evaluacion': evaluacion.id,
                         'motivo': extra.motivo, 'fecha': extra.fecha}, status=201)

    @action(detail=True, methods=['post'])
    def void(self, request, pk=None):
        ser = AnularIntentoSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        intento = Intento.objects.select_related('usuario__bombero', 'evaluacion').filter(pk=pk).first()
        if not intento:
            raise NotFound('Intento no encontrado.')
        if intento.anulado:
            raise ValidationError({'detail': 'El intento ya está anulado.'})
        intento.anulado = True
        intento.save(update_fields=['anulado'])
        services.auditar(request.user, 'intento_anulado', f'Intento {intento.id}',
                         {'usuario': intento.usuario_id, 'motivo': ser.validated_data['motivo'],
                          'porcentaje': intento.porcentaje})
        return Response(_intento_dict(intento))


class ReporteAdminViewSet(viewsets.ViewSet):
    permission_classes = ADMIN_PERMISSIONS

    def list(self, request):
        cursos = []
        for curso in Curso.objects.order_by('id'):
            inscripciones = list(Inscripcion.objects.filter(curso=curso).select_related('usuario'))
            estados, progresos, vencidos = [], [], 0
            for insc in inscripciones:
                est = services.estado_lecciones(insc.usuario, curso, preview=False)
                progresos.append(services.progreso(est)[2])
                estados.append(services.estado_alumno(insc.usuario, curso, est))
                vencidos += services.esta_vencido(insc)
            cursos.append({
                'id': curso.id,
                'titulo': curso.titulo,
                'inscritos': len(inscripciones),
                'en_curso': sum(e in ('en_curso', 'examen_disponible') for e in estados),
                'vencidos': vencidos,
                'aprobados': sum(e in ('aprobado', 'completado') for e in estados),
                'reprobados': estados.count('reprobado'),
                'completados': estados.count('completado'),
                'asistencia_presencial': sum(i.asistio_presencial for i in inscripciones),
                'progreso_promedio': round(sum(progresos) / len(progresos), 1) if progresos else 0,
            })
        return Response({'cursos': cursos})


class AuditoriaAdminViewSet(viewsets.ViewSet):
    permission_classes = ADMIN_PERMISSIONS

    def list(self, request):
        registros = RegistroAuditoria.objects.select_related('usuario__bombero')[:200]
        return Response([
            {'id': r.id,
             'usuario_nombre': services.nombre_de(r.usuario) if r.usuario else '',
             'accion': r.accion, 'objeto': r.objeto, 'detalle': r.detalle, 'fecha': r.fecha}
            for r in registros
        ])
