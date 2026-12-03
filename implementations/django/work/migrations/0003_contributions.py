from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("work", "0002_work_hierarchy")]

    operations = [
        migrations.AddField("comment", "version", models.PositiveIntegerField(db_default=1)),
        migrations.AddField("comment", "body", models.TextField()),
        migrations.AddField("comment", "work_order", models.ForeignKey(
            "work.WorkOrder", on_delete=models.DO_NOTHING, db_constraint=False, null=True,
        )),
        migrations.AddField("attachment", "project", models.ForeignKey(
            "work.Project", on_delete=models.DO_NOTHING, db_constraint=False, null=True,
        )),
        migrations.AddField("attachment", "work_order", models.ForeignKey(
            "work.WorkOrder", on_delete=models.DO_NOTHING, db_constraint=False, null=True,
        )),
    ]
