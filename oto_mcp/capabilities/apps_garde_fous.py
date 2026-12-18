"""Garde-fous d'une app : ce que son manifeste ouvre à qui ne la modifie pas, quand ça
touche à l'identité ou aux droits (`docs/apps.md` § Garde-fous).

**Des avertissements, jamais un refus** : ils partent dans `warnings` (create, update,
patch, restore, publish, validate) à qui écrit l'app, EN TÊTE de la liste — avant ceux
du HTML, pour que la borne `MAX_WARNINGS` ne les coupe jamais. Décider d'en faire des
refus n'appartient pas à ce module.

Trois cas, chacun dit UNE fois par tableau :

- **une app ouverte sans rôles** : partagée au-delà de ses éditeurs (un partage Voir ou
  Utiliser vivant) ou qui prête un accès (`acts_as`), dont le manifeste écrit (`set`,
  `add`, `remove`) sans déclarer de `roles` — chaque lecteur écrit alors tout ce que
  l'app écrit ;
- **le rôle par défaut écrit un tableau d'identité ou de droits** : ce que reçoit qui
  n'a pas de rôle à lui (`apps_roles.resserrer` sur `default_role`, le manifeste entier
  sans rôles) pose, ajoute ou supprime dans un tableau dont le NOM ressemble à des
  comptes, des rôles, des permissions, des sessions, des jetons, des invitations ou des
  clés, ou des champs qui décident d'un accès (`role`, `is_admin`, `permissions`…) ou
  qui sont un secret (`password`, `token`, `nonce`, `api_key`…) ;
- **un `add` sans périmètre de lignes** sur un tel tableau, par un rôle qui n'est pas
  nommé comme un administrateur (`admin`, `owner`…) : qui ajoute une ligne de rôle ou de
  session pour n'importe qui s'en donne une.

Lecture du TEXTE des noms (alias, champs), pas du contenu : un faux positif (un tableau
« sessions » de formations) coûte une ligne d'avertissement, un faux négatif une
élévation de droits.
"""
from __future__ import annotations

import re
from typing import Optional

from .apps_roles import resserrer

# Le nom d'un tableau (son alias dans le manifeste), dernier segment compris.
_SESSION = re.compile(
    r"(^|[_-])(sessions?|nonces?|(refresh_|access_|auth_|reset_|verification_|magic_)?tokens?"
    r"|otps?|magic_links?|auth_codes?|verification_codes?|challenges?)$", re.I)
_SECRET = re.compile(r"(^|[_-])(invitations?|invites?|api[_-]?keys?|secrets?|credentials?"
                     r"|passwords?)$", re.I)
_DROITS = re.compile(r"(^|[_-])((user|app|member|org|team)_)?(roles?|permissions?|privileges?"
                     r"|grants?|acls?|admins?|access|acces|droits|habilitations|memberships?"
                     r"|entitlements?)$"
                     r"|^(roles?|permissions?)[_-]", re.I)
_IDENTITE = re.compile(r"^(auth[_-])?(users?|utilisateurs?|profiles?|profils?|user[_-]profiles?"
                       r"|accounts?"
                       r"|identities|identity)$", re.I)

_CHAMP_ACCES = re.compile(r"^(role|roles|app_role|user_role|is_admin|admin|is_staff"
                          r"|is_superuser|is_super_admin|permissions?|privileges?|scopes?"
                          r"|access_level|grants?|entitlements?)$", re.I)
_CHAMP_SECRET = re.compile(r"^(password|password_hash|encrypted_password|token|nonce|secret"
                           r"|api_key|otp|.+_(token|nonce|secret|api_key|otp|hash))$", re.I)
_CHAMP_IDENTITE = re.compile(r"^(email|user_id|auth_id|auth_user_id|uid)$", re.I)

# Un rôle nommé comme un administrateur : celui qui gère comptes et droits, à qui ces
# écritures reviennent (le NOM seul : le serveur ne connaît pas d'autre « admin » d'app).
_ADMIN = re.compile(r"^(admins?|administrators?|super_?admins?|superusers?|owners?)$", re.I)

_NATURE = {"session": "sessions or tokens", "secret": "invitations, keys or credentials",
           "droits": "roles or permissions", "identite": "user accounts or profiles"}


def nature(alias: str) -> Optional[str]:
    """`session`, `secret`, `droits`, `identite` — ce dont le NOM du tableau a l'air —
    ou None."""
    for cle, motif in (("session", _SESSION), ("secret", _SECRET), ("droits", _DROITS),
                       ("identite", _IDENTITE)):
        if motif.search(alias):
            return cle
    return None


def champ_sensible(champ: str, nat: Optional[str]) -> bool:
    """Un champ qui décide d'un accès, un secret, ou l'identité même sur un tableau
    d'identité."""
    return bool(_CHAMP_ACCES.match(champ) or _CHAMP_SECRET.match(champ)
                or (nat and _CHAMP_IDENTITE.match(champ)))


def _ecrit_tableau(t: Optional[dict]) -> bool:
    """Le tableau est écrit : une valeur posée (`set`, que `update` et `upsert`
    empruntent), une ligne ajoutée (`add`, celle d'`upsert` comprise) ou supprimée
    (`remove`)."""
    t = t or {}
    return bool(t.get("set") or t.get("add") or t.get("remove") is True)


def ecrit(manifest: dict) -> bool:
    """Le manifeste pose, ajoute ou supprime quelque part."""
    return any(_ecrit_tableau(t) for t in ((manifest or {}).get("tables") or {}).values())


def sans_roles(manifest: dict, partagee: bool, pretee: bool) -> list[str]:
    """L'app ouverte au-delà de ses éditeurs, qui écrit, sans rôles."""
    m = manifest or {}
    if m.get("roles") or not ecrit(m) or not (partagee or pretee):
        return []
    tableaux = sorted(a for a, t in (m.get("tables") or {}).items() if _ecrit_tableau(t))
    pourquoi = " and ".join(x for x, oui in (("is shared beyond its editors", partagee),
                                             ("lends access (act_as)", pretee)) if oui)
    return [f"This app {pourquoi} and writes ({', '.join(tableaux[:10])}"
            f"{'…' if len(tableaux) > 10 else ''}) without `roles`: everyone it is shared "
            "with can write all of it. Declare `roles` with a read-only `default_role` and "
            "give writes per share (op=set_role)."]


def sensibles(manifest: dict) -> list[str]:
    """Le rôle par défaut qui écrit l'identité ou les droits, et les `add` sans
    périmètre de lignes sur ces tableaux. Une ligne par tableau."""
    m = manifest or {}
    roles = m.get("roles") or {}
    defaut = m.get("default_role") if roles else None
    qui = f"The default role `{defaut}`" if defaut else "Every viewer (no `roles`)"
    out: list[str] = []
    vu = resserrer(m, defaut).get("tables") or {}
    lignes_defaut = ((roles.get(defaut) or {}).get("rows") or {}) if defaut else {}
    for alias in sorted(vu):
        t = vu[alias] or {}
        nat = nature(alias)
        ecrits = sorted(set(t.get("set") or {}) | set(t.get("add") or []))
        if not _ecrit_tableau(t):
            continue
        if nat:
            sans = bool(t.get("add")) and not lignes_defaut.get(alias)
            out.append(f"{qui} can write table “{alias}”, which looks like "
                       f"{_NATURE[nat]}: a viewer could change who they are or what they "
                       "may do. Keep its writes to an admin role"
                       + (", and scope its rows (`rows`)." if sans else "."))
            continue
        champs = [c for c in ecrits if champ_sensible(c, nat)]
        if champs:
            out.append(f"{qui} can write {', '.join(champs)} on table “{alias}”: these "
                       "fields decide access or are secrets. Keep them to an admin role.")
    # `add` sans périmètre, par un AUTRE rôle que le défaut (le défaut est dit plus haut).
    for nom in (r for r in roles if r != defaut and not _ADMIN.match(r)):
        tables = resserrer(m, nom).get("tables") or {}
        lignes = (roles[nom] or {}).get("rows") or {}
        for alias in sorted(tables):
            if nature(alias) and (tables[alias] or {}).get("add") and not lignes.get(alias):
                out.append(f"Role `{nom}` can add rows to “{alias}”, which looks like "
                           f"{_NATURE[nature(alias)]}, without a row scope (`rows`): it "
                           "can add one for anyone. Scope it, or keep it to an admin role.")
    return out
