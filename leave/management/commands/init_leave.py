from django.core.management.base import BaseCommand
from leave.models import LeaveType, Threshold, ROLES

DEFAULTS = {"PT": 3}


class Command(BaseCommand):
    help = "休暇種別と職種別の注意基準（PTは3人分）を作成（再実行可）"

    def handle(self, *args, **options):
        LeaveType.objects.get_or_create(name="休暇")
        for role, _ in ROLES:
            # 新しく作るときだけ、PTは「3人分以上で注意」を初期値にする
            Threshold.objects.get_or_create(
                role=role, defaults={"count": DEFAULTS.get(role)}
            )
        self.stdout.write("初期設定を確認しました。既存の注意基準は変更していません。")
