"""Mettre le manifeste d'un banc d'app au STANDARD DE SÉCURITÉ (`apps_garde_fous`,
`docs/apps.md` § App security standard) sans changer ce qu'il éprouve : un rôle par
défaut `viewer` en lecture seule, un rôle `member` qui garde tout, à poser sur le
partage de qui écrit par l'app (`op=set_role`). Une app exposée (Utiliser, prêt) hors
standard ne s'écrirait, ne se partagerait ni ne se prêterait plus."""


def conforme(manifest: dict) -> dict:
    if not manifest or manifest.get("roles"):
        return manifest
    tables = manifest.get("tables") or {}
    # `member` avant `viewer` : l'ordre où JSONB range les clés (longueur, puis octets).
    # Un ordre de rôles différent, relu de la base, ne déclare plus « les mêmes rôles »
    # (`apps._auteur_garde` compare `role_order`) — défaut à part, hors de ce banc.
    return {**manifest,
            "roles": {"member": {},
                      "viewer": {"tables": {a: {"set": {}, "add": []} for a in tables}}},
            "default_role": "viewer"}


def membre(app_op, principal_type: str, principal_id: str, **kw):
    """Le rôle `member` sur un partage existant : `app_op` est le geste du banc, appelé
    par qui gouverne l'app."""
    return app_op(op="set_role", principal_type=principal_type,
                  principal_id=str(principal_id), role="member", **kw)
