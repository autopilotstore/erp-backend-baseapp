"""Migrate every non-standard user to Role Profile "Business Owner"."""

from baseapp.utils import sync_business_owner_role_profile


def execute():
    sync_business_owner_role_profile()
