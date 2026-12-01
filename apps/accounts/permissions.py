"""Staff vs Admin permissions (ADM-4, SPEC §2), derived from User.role.

No Django groups or per-user permission rows: the role alone decides, so what someone may do
can't drift away from what their role says (the same idea as User.is_staff).

- Admin: everything, including staff accounts, payments and the staff action log.
- Staff: products, stock and orders. No users (passwords), no payments, no action log.
"""

_CATALOG_MODELS = ("category", "product", "variant", "productimage")

# Django permission codenames ("<app_label>.<action>_<model>") a Staff user holds.
STAFF_PERMISSIONS: frozenset[str] = frozenset(
    {
        # ADM-1: the catalog through the admin. Deleting anything that was ever ordered fails
        # anyway (OrderItem → Variant is PROTECT); deactivating a product is the normal way.
        *(
            f"catalog.{action}_{model}"
            for model in _CATALOG_MODELS
            for action in ("view", "add", "change", "delete")
        ),
        # INV-4: stock adjustments are an append-only log.
        "inventory.view_stockadjustment",
        "inventory.add_stockadjustment",
        # Orders are read-only in the admin; staff move them in the fulfilment view (/staff/).
        "orders.view_order",
    }
)


def role_has_perm(role: str, perm: str) -> bool:
    if role == "admin":
        return True
    return role == "staff" and perm in STAFF_PERMISSIONS


def role_has_module_perms(role: str, app_label: str) -> bool:
    if role == "admin":
        return True
    return role == "staff" and any(p.startswith(f"{app_label}.") for p in STAFF_PERMISSIONS)
