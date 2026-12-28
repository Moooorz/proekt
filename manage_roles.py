"""Локальное управление ролями (Control Plane).
  python manage_roles.py list
  python manage_roles.py create auditor "Аудитор" analytics:read,reports:read dashboard,analytics,reports,profile
  python manage_roles.py assign user@mail.ru auditor
"""
import sys

from backend.config import load_dotenv_file
from backend.db import Database

load_dotenv_file()
db, args = Database(), sys.argv[1:]
if args[:1] == ["list"]:
    for r in db.list_roles():
        print(r["name"], r["label"], ",".join(r["permissions"]))
elif args[:1] == ["create"] and len(args) == 5:
    perms = args[3].split(",") + ["profile:self"]
    db.upsert_role(args[1], args[2], pages=args[4].split(","), permissions=perms, landing="profile.html")
    print("Роль сохранена")
elif args[:1] == ["assign"] and len(args) == 3:
    user = next((u for u in db.list_users() if u["email"] == args[1].lower()), None)
    if not user or args[2] not in [r["name"] for r in db.list_roles()]:
        sys.exit("Нет такого пользователя или роли")
    db.approve_account(user["id"], args[2])
    print("Роль назначена")
else:
    print(__doc__)
