from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction

from bomberos.models import Modulo, Tenant, TenantModulo
from cursos.permissions import GRUPOS


class Command(BaseCommand):
    help = ('Habilita la plataforma de cursos (de forma idempotente): módulo "cursos" para cada tenant '
            'y grupos de roles. No crea cursos.')

    @transaction.atomic
    def handle(self, *args, **opts):
        modulo, _ = Modulo.objects.get_or_create(
            clave='cursos', defaults={'nombre': 'Cursos', 'descripcion': 'Plataforma de cursos (LMS).'})
        if not Tenant.objects.exists():
            Tenant.objects.create(nombre='Tercera Compañía', subdominio='tercera')
        for tenant in Tenant.objects.all():
            TenantModulo.objects.get_or_create(tenant=tenant, modulo=modulo, defaults={'is_active': True})
        for nombre in GRUPOS.values():
            Group.objects.get_or_create(name=nombre)
        if opts['verbosity']:
            self.stdout.write(self.style.SUCCESS('Plataforma de cursos habilitada.'))
