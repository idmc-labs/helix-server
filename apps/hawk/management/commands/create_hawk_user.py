import os
import typing

from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.users.enums import USER_ROLE
from apps.users.models import Portfolio, User

# Held by Hawk's account. A user with the email who does not hold it is not the Hawk account.
HAWK_ACCOUNT_PERMISSION = "hulk.trigger_hulkbulkedit"
HAWK_PERMISSIONS = (
    HAWK_ACCOUNT_PERMISSION,
    "hulk.bulk_edit_fill_pcode",
    "hulk.bulk_edit_fill_event_narrative",
)

HAWK_USER_FIELDS = {
    "first_name": "Hawk",
    "last_name": "",
    "is_active": True,
    "is_staff": False,
    "is_superuser": False,
}


def _get_permission(perm: str) -> Permission:
    app_label, codename = perm.split(".")
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def _get_permissions():
    return [_get_permission(perm) for perm in HAWK_PERMISSIONS]


class Command(BaseCommand):
    """
    Creates or updates Hawk's Helix user. Safe to run on every deploy.

    The account is the user whose email matches `--email` (case-insensitive). Like users who sign
    up, a new account gets the email as its username. An existing user with the email must hold
    `hulk.trigger_hulkbulkedit`, so the command never turns another user into the Hawk account.

    The user holds exactly the Hawk bulk-edit permissions as user permissions, and no role besides
    the GUEST portfolio every Helix user gets. Role groups are reset from portfolios on every user
    save (login included), so a group would not keep these permissions.
    """

    help = "Create or update Hawk's Helix user, which may only run Hawk bulk edits (triggerHulkBulkEdit)."

    def add_arguments(self, parser):
        parser.add_argument("--email", help="Email (and username) of the account. Default: the HAWK_BOT_EMAIL setting.")
        parser.add_argument(
            "--password-env",
            required=True,
            help="Name of the environment variable holding the password. The password is never read from argv.",
        )

    @transaction.atomic
    def handle(self, *args, email, password_env, **options):
        email = email or settings.HAWK_BOT_EMAIL
        password = os.environ.get(password_env, "")
        if not password:
            raise CommandError(f"Environment variable {password_env} is empty or unset.")

        user = self._find_account(email)
        created = user is None
        if created:
            user = User(username=email, email=email, **HAWK_USER_FIELDS)
            user.set_password(password)
            user.save()
            self.stdout.write(self.style.SUCCESS(f"Created user {email}."))
        else:
            changed_fields = [field for field, value in HAWK_USER_FIELDS.items() if getattr(user, field) != value]
            password_changed = not user.check_password(password)
            for field in changed_fields:
                setattr(user, field, HAWK_USER_FIELDS[field])
            if password_changed:
                user.set_password(password)
            if changed_fields or password_changed:
                user.save()
            self.stdout.write(f"User {user.email} exists. Fields changed: {', '.join(changed_fields) or 'none'}.")
            self.stdout.write(f"Password {'changed' if password_changed else 'unchanged'}.")

        permissions_changed = self._sync_permissions(user)
        if not created:
            self.stdout.write(f"Permissions {'changed' if permissions_changed else 'unchanged'}.")

    def _find_account(self, email: str) -> typing.Optional[User]:
        users = list(User.objects.filter(email__iexact=email).order_by("pk"))
        if not users:
            return None
        if len(users) > 1:
            ids = ", ".join(str(user.pk) for user in users)
            raise CommandError(f"Several users have email {email!r} ignoring case (ids {ids}); keep one.")
        user = users[0]
        if not user.user_permissions.filter(pk=_get_permission(HAWK_ACCOUNT_PERMISSION).pk).exists():
            raise CommandError(
                f"User {user.pk} with email {user.email!r} does not hold {HAWK_ACCOUNT_PERMISSION}, so it is not "
                "the Hawk account. Use another --email, or grant the permission to adopt this user."
            )
        return user

    def _sync_permissions(self, user: User) -> bool:
        """Leaves the user with only the GUEST portfolio and exactly the Hawk permissions."""
        changed = False
        extra_portfolios = Portfolio.objects.filter(user=user).exclude(role=USER_ROLE.GUEST)
        if extra_portfolios.exists():
            # post_delete gives the user back a GUEST portfolio and resets the role groups.
            extra_portfolios.delete()
            changed = True

        groups_before = set(user.groups.values_list("pk", flat=True))
        user.set_highest_role()
        if set(user.groups.values_list("pk", flat=True)) != groups_before:
            changed = True

        permissions = _get_permissions()
        if set(user.user_permissions.values_list("pk", flat=True)) != {perm.pk for perm in permissions}:
            user.user_permissions.set(permissions)
            changed = True
        return changed
