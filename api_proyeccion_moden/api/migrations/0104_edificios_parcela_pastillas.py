from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0103_etiquetas_y_resumen_kilos'),
    ]

    operations = [
        migrations.AddField(
            model_name='edificio',
            name='parcela_bastidores',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='proyecto',
            name='pastilla',
            field=models.CharField(blank=True, default='', max_length=20),
        ),
        migrations.AddField(
            model_name='proyecto',
            name='pastilla_orden',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='proyecto',
            name='metros_cuadrados',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=9, null=True),
        ),
        migrations.AddField(
            model_name='proyecto',
            name='oculto_planificacion',
            field=models.BooleanField(default=False),
        ),
    ]
