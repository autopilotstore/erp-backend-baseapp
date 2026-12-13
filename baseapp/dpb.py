"""Dynamic Product Bundle (DPB) transaction rules.

Rules decided 2026-12-13, mirroring ERPNext's built-in Product Bundle:

- component prices come from the document's `selling_price_list`
  (Customer -> Customer Group -> POS Profile), with `valuation_rate` fallback;
- `Component Priced`: the backend fills the bundle row `rate` with
  sum(qty x rate) / bundle qty, then resets discount/margin on that row;
- `Fixed Package`: bundle row keeps its own rate and every selection rate is 0;
- selection `qty` is per one bundle unit; stock/consumption qty is multiplied by
  the bundle row's stock qty when the selections are mirrored into `packed_items`;
- the rules run on every `validate()`, drafts included (same as Product Bundle,
  which rebuilds its packing list on every save);
- with `update_stock = 0` the selections are kept but no component stock moves
  (Delivery Note is outside the DPB scope).
"""

import frappe
from frappe import _
from frappe.utils import cint, flt
from erpnext.stock.doctype.packed_item.packed_item import get_packed_item_details
from erpnext.stock.get_item_details import get_conversion_factor, get_item_price

FIXED_PACKAGE = "Fixed Package"
COMPONENT_PRICED = "Component Priced"
PRICING_MODES = (FIXED_PACKAGE, COMPONENT_PRICED)


def validate_dynamic_bundle_pricing_mode(doc, method=None):
    """Item: a dynamic bundle must declare how its price is derived."""
    if not cint(doc.get("is_dynamic_product_bundle")):
        return

    if not doc.get("bundle_pricing_mode"):
        frappe.throw(
            _(
                "Item {0} is a Dynamic Product Bundle. Set Bundle Pricing Mode "
                "to 'Fixed Package' or 'Component Priced'."
            ).format(frappe.bold(doc.name or doc.item_code))
        )

    if doc.bundle_pricing_mode not in PRICING_MODES:
        frappe.throw(
            _("Bundle Pricing Mode {0} is not valid. Use 'Fixed Package' or 'Component Priced'.").format(
                frappe.bold(doc.bundle_pricing_mode)
            )
        )


def validate_dynamic_bundle_lines(doc, method=None):
    """Sales Invoice / POS Invoice: validate and price dynamic bundle lines."""
    rows = [row for row in (doc.get("items") or []) if row.get("item_code")]
    if not rows:
        return

    dynamic = _dynamic_item_map({row.item_code for row in rows})
    if not dynamic:
        return

    caches = {"item": {}, "options": {}, "dpb_items": {}, "uoms": {}}
    priced = False

    for row in rows:
        info = dynamic.get(row.item_code)
        if not info:
            continue

        _validate_line(row, info, caches)
        if info.bundle_pricing_mode == COMPONENT_PRICED:
            _price_component_priced(doc, row)
            priced = True
        else:
            _reset_selection_rates(row)

    if priced:
        doc.calculate_taxes_and_totals()

    _sync_packed_items(doc, rows, dynamic, caches)


def _dynamic_item_map(item_codes):
    records = frappe.get_all(
        "Item",
        filters={"name": ["in", list(item_codes)]},
        fields=["name", "is_dynamic_product_bundle", "bundle_pricing_mode"],
    )
    return {d.name: d for d in records if cint(d.is_dynamic_product_bundle)}


def _selections(row):
    """Child rows of a bundle line, normalised to documents.

    A document built straight from a dict (e.g. `frappe.get_doc({...})`) can
    still hold the nested rows as plain dicts until it is saved, so they are
    converted here before any attribute access or mutation.
    """
    rows = row.get("bundle_selections") or []
    if rows and isinstance(rows[0], dict):
        rows = [
            frappe.get_doc({"doctype": "Dynamic Bundle Selection", **row_dict})
            for row_dict in rows
        ]
        row.set("bundle_selections", rows)
    return row.get("bundle_selections") or []


def _validate_line(row, info, caches):
    selections = _selections(row)
    if not selections:
        frappe.throw(
            _("Row #{0}: Dynamic bundle {1} needs at least one component selection.").format(
                row.idx, frappe.bold(row.item_code)
            )
        )

    if not info.bundle_pricing_mode:
        frappe.throw(
            _("Row #{0}: Item {1} has no Bundle Pricing Mode. Set it on the Item first.").format(
                row.idx, frappe.bold(row.item_code)
            )
        )

    options = _bundle_options(row.item_code, caches)
    dpb_items = _bundle_items(row.item_code, caches)
    fixed_items = [d for d in dpb_items if not d.bundle_option]

    option_totals = {}
    seen_fixed = set()

    for selection in selections:
        if not selection.get("item_code"):
            frappe.throw(
                _("Row #{0}: Component selection needs an item.").format(row.idx)
            )

        if selection.item_code == row.item_code:
            frappe.throw(
                _("Row #{0}: Item {1} cannot be a component of itself.").format(
                    row.idx, frappe.bold(selection.item_code)
                )
            )

        qty = flt(selection.qty)
        if qty <= 0:
            frappe.throw(
                _("Row #{0}: Component {1} needs a quantity greater than zero.").format(
                    row.idx, frappe.bold(selection.item_code)
                )
            )

        selection.uom = selection.get("uom") or _item_stock_uom(selection.item_code, caches)
        _validate_uom(selection, row, caches)

        if selection.get("bundle_option"):
            selection.is_fixed = 0
            option = options.get(selection.bundle_option)
            if not option:
                frappe.throw(
                    _("Row #{0}: Option {1} does not belong to package {2}.").format(
                        row.idx, frappe.bold(selection.bundle_option), frappe.bold(row.item_code)
                    )
                )
            if cint(option.disabled):
                frappe.throw(
                    _("Row #{0}: Option {1} is disabled and cannot be selected.").format(
                        row.idx, frappe.bold(option.name)
                    )
                )

            option_totals[option.name] = option_totals.get(option.name, 0.0) + qty

            allowed = [
                d
                for d in dpb_items
                if d.bundle_option == option.name
                and d.item == selection.item_code
                and (d.uom or "") == (selection.uom or "")
            ]
            if allowed:
                _validate_item_bounds(row, selection, qty, allowed[0])
            elif option.filter_type == "Item":
                frappe.throw(
                    _("Row #{0}: Item {1} is not part of option {2}.").format(
                        row.idx, frappe.bold(selection.item_code), frappe.bold(option.name)
                    )
                )
            # filter_type = Item Group: membership is resolved by the cashier screen,
            # the backend only enforces the option qty limits above.
            continue

        selection.is_fixed = 1
        fixed = [
            d
            for d in fixed_items
            if d.item == selection.item_code and (d.uom or "") == (selection.uom or "")
        ]
        if not fixed:
            frappe.throw(
                _("Row #{0}: Item {1} is not a fixed component of package {2}.").format(
                    row.idx, frappe.bold(selection.item_code), frappe.bold(row.item_code)
                )
            )
        expected_qty = flt(fixed[0].min_qty)
        if expected_qty and qty != expected_qty:
            frappe.throw(
                _("Row #{0}: Fixed component {1} must keep qty {2}.").format(
                    row.idx, frappe.bold(selection.item_code), expected_qty
                )
            )
        _validate_item_bounds(row, selection, qty, fixed[0])
        seen_fixed.add((selection.item_code, selection.uom))

    for fixed in fixed_items:
        key = (fixed.item, fixed.uom or _item_stock_uom(fixed.item, caches))
        if key not in seen_fixed:
            frappe.throw(
                _("Row #{0}: Fixed component {1} of package {2} is missing.").format(
                    row.idx, frappe.bold(fixed.item), frappe.bold(row.item_code)
                )
            )

    for option_name, total in option_totals.items():
        option = options[option_name]
        if flt(option.min_qty) and total < flt(option.min_qty):
            frappe.throw(
                _("Row #{0}: Option {1} needs at least {2}, got {3}.").format(
                    row.idx, frappe.bold(option_name), option.min_qty, total
                )
            )
        if flt(option.max_qty) and total > flt(option.max_qty):
            frappe.throw(
                _("Row #{0}: Option {1} allows at most {2}, got {3}.").format(
                    row.idx, frappe.bold(option_name), option.max_qty, total
                )
            )


def _validate_item_bounds(row, selection, qty, dpb_item):
    if flt(dpb_item.min_qty) and qty < flt(dpb_item.min_qty):
        frappe.throw(
            _("Row #{0}: Component {1} needs at least {2}, got {3}.").format(
                row.idx, frappe.bold(selection.item_code), dpb_item.min_qty, qty
            )
        )
    if flt(dpb_item.max_qty) and qty > flt(dpb_item.max_qty):
        frappe.throw(
            _("Row #{0}: Component {1} allows at most {2}, got {3}.").format(
                row.idx, frappe.bold(selection.item_code), dpb_item.max_qty, qty
            )
        )


def _validate_uom(selection, row, caches):
    valid_uoms = _item_uoms(selection.item_code, caches)
    if selection.uom not in valid_uoms:
        frappe.throw(
            _("Row #{0}: UOM {1} is not configured for Item {2}.").format(
                row.idx, frappe.bold(selection.uom), frappe.bold(selection.item_code)
            )
        )


def _bundle_options(bundle_item, caches):
    if bundle_item not in caches["options"]:
        records = frappe.get_all(
            "Dynamic Product Bundle Option",
            filters={"bundle_item": bundle_item},
            fields=["name", "min_qty", "max_qty", "filter_type", "disabled"],
        )
        caches["options"][bundle_item] = {d.name: d for d in records}
    return caches["options"][bundle_item]


def _bundle_items(bundle_item, caches):
    if bundle_item not in caches["dpb_items"]:
        caches["dpb_items"][bundle_item] = frappe.get_all(
            "Dynamic Product Bundle Item",
            filters={"bundle_item": bundle_item},
            fields=["item", "bundle_option", "min_qty", "max_qty", "uom"],
        )
    return caches["dpb_items"][bundle_item]


def _item_stock_uom(item_code, caches):
    info = _item_info(item_code, caches)
    return info.stock_uom if info else None


def _item_uoms(item_code, caches):
    if item_code not in caches["uoms"]:
        info = _item_info(item_code, caches)
        uoms = {info.stock_uom} if info else set()
        uoms.update(
            frappe.get_all("UOM Conversion Detail", filters={"parent": item_code}, pluck="uom")
        )
        uoms.discard(None)
        caches["uoms"][item_code] = uoms
    return caches["uoms"][item_code]


def _item_info(item_code, caches):
    if item_code not in caches["item"]:
        caches["item"][item_code] = frappe.db.get_value(
            "Item", item_code, ["stock_uom", "valuation_rate"], as_dict=True
        )
    return caches["item"][item_code]


def _price_component_priced(doc, row):
    """Rate = sum over components of (qty per bundle unit x rate).

    Selection qty is per bundle unit, so its amount is scaled by the bundle
    qty; the bundle row rate stays per unit (total / bundle qty).
    """
    precision = row.precision("rate")
    bundle_qty = flt(row.qty)
    total = 0.0

    for selection in _selections(row):
        rate = _component_rate(doc, selection)
        selection.rate = flt(rate, precision)
        selection.amount = flt(flt(selection.qty) * bundle_qty * flt(rate), precision)
        total += flt(selection.amount)

    row.rate = flt(total / bundle_qty, precision) if bundle_qty else 0.0
    row.amount = flt(flt(row.rate) * bundle_qty, precision)
    row.discount_percentage = 0
    row.discount_amount = 0
    if row.meta.has_field("margin_rate_or_amount"):
        row.margin_rate_or_amount = 0


def _reset_selection_rates(row):
    for selection in _selections(row):
        selection.rate = 0
        selection.amount = 0


def _component_rate(doc, selection):
    """Price list rate of the component in its selected UOM, valuation fallback."""
    price_list = doc.get("selling_price_list")
    if price_list:
        prices = get_item_price(
            {
                "price_list": price_list,
                "uom": selection.uom,
                "transaction_date": doc.get("posting_date") or doc.get("transaction_date"),
                "customer": doc.get("customer"),
            },
            selection.item_code,
        )
        if prices:
            return flt(prices[0].price_list_rate)

    return flt(frappe.db.get_value("Item", selection.item_code, "valuation_rate"))


def _sync_packed_items(doc, rows, dynamic, caches):
    """Mirror selections into packed_items so ERPNext moves component stock.

    The bundle item itself is a non-stock item, so without these rows no stock
    ledger entry would be posted for the chosen components.
    """
    if not doc.meta.has_field("packed_items"):
        return
    if not cint(doc.get("update_stock")):
        # ERPNext cleared packed_items for this document; nothing moves.
        return

    dynamic_codes = set(dynamic)
    kept = [p for p in (doc.get("packed_items") or []) if p.get("parent_item") not in dynamic_codes]
    doc.set("packed_items", kept)

    for row in rows:
        if row.item_code not in dynamic:
            continue

        bundle_stock_qty = flt(row.get("stock_qty") or row.qty)
        for selection in _selections(row):
            info = _item_info(selection.item_code, caches)
            if not info:
                continue

            conversion = flt(
                get_conversion_factor(selection.item_code, selection.uom).get("conversion_factor")
            ) or 1.0
            packed_qty = flt(
                flt(selection.qty) * conversion * bundle_stock_qty,
                frappe.get_precision("Packed Item", "qty"),
            )
            if not packed_qty:
                continue

            item_data = get_packed_item_details(selection.item_code, doc.company)
            doc.append(
                "packed_items",
                {
                    "parent_item": row.item_code,
                    "parent_detail_docname": row.name or row.idx,
                    "item_code": selection.item_code,
                    "item_name": item_data.item_name,
                    "description": item_data.description,
                    "qty": packed_qty,
                    "uom": info.stock_uom,
                    "conversion_factor": 1,
                    "rate": flt(selection.rate),
                    "warehouse": row.get("warehouse") or item_data.default_warehouse,
                },
            )
