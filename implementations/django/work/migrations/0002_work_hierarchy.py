import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('directory', '0001_initial'),
        ('work', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='Customer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('updated_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('version', models.PositiveIntegerField(db_default=1)),
                ('organisation', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation')),
                ('name', models.TextField()),
                ('contact_name', models.TextField(null=True)),
                ('email', models.TextField(null=True)),
                ('phone', models.TextField(null=True)),
                ('postal_address', models.TextField(null=True)),
                ('notes', models.TextField(null=True)),
                ('state', models.TextField(db_default='active')),
            ],
            options={
                'db_table': 'customers',
                'abstract': False,
                'managed': False,
                'indexes': [],
                'constraints': [],
            },
        ),
        migrations.CreateModel(
            name='Project',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('updated_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('version', models.PositiveIntegerField(db_default=1)),
                ('organisation', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation')),
                ('customer', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='work.customer')),
                ('name', models.TextField()),
                ('description', models.TextField(null=True)),
                ('budget_minor', models.BigIntegerField()),
                ('state', models.TextField(db_default='active')),
            ],
            options={
                'db_table': 'projects',
                'abstract': False,
                'managed': False,
                'indexes': [],
                'constraints': [],
            },
        ),
        migrations.AddField(
            model_name='workorder',
            name='version',
            field=models.PositiveIntegerField(db_default=1),
        ),
        migrations.AddField(
            model_name='workorder',
            name='organisation',
            field=models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation'),
        ),
        migrations.AddField(
            model_name='workorder',
            name='project',
            field=models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='work.project'),
        ),
        migrations.AddField(
            model_name='workorder',
            name='owner_membership',
            field=models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='directory.membership'),
        ),
        migrations.AddField(
            model_name='workorder',
            name='number',
            field=models.BigIntegerField(),
        ),
        migrations.AddField(
            model_name='workorder',
            name='title',
            field=models.TextField(),
        ),
        migrations.AddField(
            model_name='workorder',
            name='description',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='workorder',
            name='priority',
            field=models.TextField(db_default='normal'),
        ),
        migrations.AddField(
            model_name='workorder',
            name='due_date',
            field=models.DateField(null=True),
        ),
        migrations.AlterField(
            model_name='workorder',
            name='state',
            field=models.TextField(db_default='draft'),
        ),
        migrations.AddField(
            model_name='workorder',
            name='last_reason',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='workorder',
            name='approved_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='workorder',
            name='closed_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='workordercounter',
            name='organisation',
            field=models.OneToOneField(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation'),
        ),
        migrations.AddField(
            model_name='task',
            name='version',
            field=models.PositiveIntegerField(db_default=1),
        ),
        migrations.AddField(
            model_name='task',
            name='organisation',
            field=models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation'),
        ),
        migrations.AddField(
            model_name='task',
            name='work_order',
            field=models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='work.workorder'),
        ),
        migrations.AddField(
            model_name='task',
            name='assignee_membership',
            field=models.ForeignKey(db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, to='directory.membership'),
        ),
        migrations.AddField(
            model_name='task',
            name='title',
            field=models.TextField(),
        ),
        migrations.AddField(
            model_name='task',
            name='description',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='task',
            name='position',
            field=models.PositiveIntegerField(),
        ),
        migrations.AddField(
            model_name='task',
            name='estimated_minutes',
            field=models.PositiveIntegerField(),
        ),
        migrations.AddField(
            model_name='task',
            name='actual_minutes',
            field=models.PositiveIntegerField(null=True),
        ),
        migrations.AddField(
            model_name='task',
            name='hourly_rate_minor',
            field=models.BigIntegerField(),
        ),
        migrations.AddField(
            model_name='task',
            name='scheduled_start',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='task',
            name='scheduled_end',
            field=models.DateTimeField(null=True),
        ),
        migrations.AlterField(
            model_name='task',
            name='state',
            field=models.TextField(db_default='to_do'),
        ),
        migrations.AddField(
            model_name='task',
            name='last_reason',
            field=models.TextField(null=True),
        ),
        migrations.CreateModel(
            name='Comment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('updated_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('organisation', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation')),
                ('task', models.ForeignKey(db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, to='work.task')),
                ('author_membership', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='directory.membership')),
            ],
            options={
                'db_table': 'comments',
                'abstract': False,
                'managed': False,
                'indexes': [],
                'constraints': [],
            },
        ),
        migrations.CreateModel(
            name='Attachment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('updated_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
                ('organisation', models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, to='directory.organisation')),
                ('task', models.ForeignKey(db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, to='work.task')),
                ('uploader_membership', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='directory.membership')),
                ('object_key', models.TextField()),
                ('file_name', models.TextField()),
                ('media_type', models.TextField()),
                ('size_bytes', models.PositiveIntegerField()),
            ],
            options={
                'db_table': 'attachments',
                'abstract': False,
                'managed': False,
                'indexes': [],
                'constraints': [],
            },
        ),
    ]
