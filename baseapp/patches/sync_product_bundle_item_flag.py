"""Backfill Item.is_product_bundle from existing Product Bundle records.

Fresh installs get the flag from the Product Bundle doc_events on every save.
This patch reconciles sites that already had Product Bundles (or stale manual
flags) before the sync hook existed.
"""

import frappe

from baseapp.utils import _set_product_bundle_flag


def execute():
	bundles = frappe.get_all(
		"Product Bundle",
		fields=["new_item_code", "disabled"],
		limit_page_length=0,
	)
	expected = {
		row.new_item_code: 0 if row.disabled else 1
		for row in bundles
		if row.new_item_code
	}

	for item_code, flag in expected.items():
		_set_product_bundle_flag(item_code, flag)

	# Clear stale manual flags: items marked as a bundle without a Product Bundle.
	flagged = frappe.get_all(
		"Item",
		filters={"is_product_bundle": 1},
		pluck="name",
		limit_page_length=0,
	)
	for item_code in flagged:
		if item_code not in expected:
			_set_product_bundle_flag(item_code, 0)
