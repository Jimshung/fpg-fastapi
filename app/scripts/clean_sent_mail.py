"""清掉寄件備份裡過期的公告信（預設只預覽，不刪）。

用法:
  python -m app.scripts.clean_sent_mail                 # 預覽：90 天前的公告信有幾封
  python -m app.scripts.clean_sent_mail --delete        # 移到垃圾桶（30 天內可救回）
  python -m app.scripts.clean_sent_mail --days 60

GitHub Actions 的紀錄是公開的：只印封數，不印地址或主旨。
"""
from __future__ import annotations

import argparse
import logging
import sys

from app.core.config import settings
from app.services.mail_cleanup import SUBJECT_PREFIXES, cleanup

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="清理寄件備份的舊公告信")
    p.add_argument("--days", type=int, default=90, help="保留天數（預設 90）")
    p.add_argument("--delete", action="store_true", help="真的移到垃圾桶；不加則只預覽")
    p.add_argument("--prefix", action="append", help="主旨前綴（預設【FPG、【PCC；測試用）")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.days < 7:
        # 保護：避免誤設很小的值清掉近期信件（測試請用 --prefix 限定主旨）
        if not args.prefix:
            logger.error("--days 小於 7 時必須搭配 --prefix")
            return 2
    if not (settings.GMAIL_ADDRESS and settings.GMAIL_APP_PASSWORD and settings.MAIL_TO):
        logger.error("缺少 GMAIL_ADDRESS／GMAIL_APP_PASSWORD／MAIL_TO")
        return 2
    count = cleanup(
        user=settings.GMAIL_ADDRESS,
        password=settings.GMAIL_APP_PASSWORD,
        recipient=settings.MAIL_TO,
        days=args.days,
        delete=args.delete,
        prefixes=tuple(args.prefix) if args.prefix else SUBJECT_PREFIXES,
    )
    verb = "已移到垃圾桶" if args.delete else "符合條件（預覽，未刪除）"
    logger.info("%s 天前的公告信：%s %s 封", args.days, verb, count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
