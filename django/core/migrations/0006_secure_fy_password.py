from django.contrib.auth.hashers import identify_hasher, make_password
from django.db import migrations, models


def migrate_fy_passwords(apps, schema_editor):
    UserProfile = apps.get_model('core', 'UserProfile')
    for profile in UserProfile.objects.all():
        stored = profile.financial_year_password or ''
        if not stored or stored == 'admin':
            profile.financial_year_password = ''
            profile.save(update_fields=['financial_year_password'])
            continue
        try:
            identify_hasher(stored)
        except ValueError:
            profile.financial_year_password = make_password(stored)
            profile.save(update_fields=['financial_year_password'])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_backfill_user_profiles'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userprofile',
            name='financial_year_password',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Hashed password required to switch financial year',
                max_length=128,
            ),
        ),
        migrations.RunPython(migrate_fy_passwords, migrations.RunPython.noop),
    ]
