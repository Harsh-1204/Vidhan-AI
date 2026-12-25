"""Interactive setup script to create a dedicated VidhanAI administrator account.

Safety rules:
    - Does NOT modify or promote existing non-admin users automatically.
    - Uses masked password entry via getpass (never prints or logs passwords).
    - Enforces minimum password complexity before saving.

Usage:
    .\.venv\Scripts\python.exe scripts\setup\create_admin_user.py
"""
from __future__ import annotations

import getpass
import os
import re
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import create_app
from models import User, db


def main() -> int:
    print("=== VidhanAI Dedicated Administrator Setup ===")
    print("Note: Existing regular accounts will not be altered.")

    email = input("Admin Email: ").strip().lower()
    if not re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", email):
        print("Error: Invalid email format.")
        return 1

    username = input("Admin Username: ").strip()
    if len(username) < 3:
        print("Error: Username must be at least 3 characters.")
        return 1

    full_name = input("Full Name (optional): ").strip() or username

    password = getpass.getpass("Admin Password (min 10 chars): ")
    confirm = getpass.getpass("Confirm Password: ")
    if password != confirm:
        print("Error: Passwords do not match.")
        return 1
    if len(password) < 10:
        print("Error: Admin password must be at least 10 characters.")
        return 1

    app = create_app()
    with app.app_context():
        existing_email = User.query.filter_by(email=email).first()
        existing_username = User.query.filter_by(username=username).first()
        if existing_email or existing_username:
            print("Error: An account with that email or username already exists.")
            print("This script only creates a dedicated new admin account without modifying existing users.")
            return 1

        admin = User(
            email=email,
            username=username,
            full_name=full_name,
            is_active=True,
            is_admin=True,
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        print(f"[ok] Dedicated administrator account created (id={admin.id}, username={admin.username}, is_admin={admin.is_admin}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
