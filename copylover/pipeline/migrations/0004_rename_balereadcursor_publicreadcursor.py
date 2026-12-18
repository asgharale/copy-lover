from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pipeline", "0003_telegramreadcursor_watch_started_at_balereadcursor")]

    operations = [
        migrations.RenameModel("BaleReadCursor", "PublicReadCursor"),
        migrations.AlterField("publicreadcursor", "peer_id", models.CharField(max_length=100)),
    ]
