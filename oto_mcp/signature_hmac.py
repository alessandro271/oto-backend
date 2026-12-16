"""La signature HMAC d'une source, DÉCRITE par des paramètres — jamais par du code.

Une source qui signe ses livraisons le fait presque toujours de la même façon : un
HMAC d'un message fait du corps BRUT (et parfois d'un horodatage, d'un identifiant),
posé dans UN en-tête, encodé en hexadécimal ou en base64, parfois précédé d'un préfixe
(`sha256=`, `v0=`, `v1,`) ou rangé parmi des paires `clé=valeur` (`t=…,v1=…`). Ce qui
change d'une source à l'autre tient donc dans une poignée de PARAMÈTRES
(`ParametresHmac`) : un fournisseur connu est un jeu de paramètres nommé
(`PRESETS`, une donnée), et toute autre source se décrit par le propriétaire de
l'agent — sans une ligne de code de plus (`runner_hook`, schéma `hmac`).

Module PUR : ni base, ni réseau, ni secret stocké. Il valide une description
(`depuis_dict`) et juge une livraison (`verifier`).

## Ce qui est volontairement FERMÉ

- **Le message signé est un choix dans une liste** (`SIGNES`), pas un gabarit libre :
  un langage de gabarit appliqué à des octets reçus est une surface de plus, et les
  quatre formes connues couvrent les sources rencontrées (corps seul — GitHub,
  Shopify ; `{t}.{corps}` — Stripe ; `v0:{t}:{corps}` — Slack ; `{id}.{t}.{corps}` —
  Standard Webhooks).
- **L'algorithme est un choix dans une liste** (`ALGORITHMES`) : `sha256` par défaut,
  `sha1` pour les sources anciennes, `sha512`. Jamais MD5.

## Les propriétés tenues (les mêmes que `runner_hook` pour Standard Webhooks)

- Vérifiée sur les OCTETS reçus, avant tout parse JSON.
- Comparaison à TEMPS CONSTANT, et sur TOUTES les signatures présentes (pas de
  court-circuit) ; le HMAC est calculé même quand l'en-tête manque ou ne se décode pas.
- L'horodatage n'est jugé que pour une signature VALIDE (`stale` ne se dit qu'à qui
  a prouvé détenir le secret) ; une description qui SIGNE un horodatage l'EXIGE.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import math
import re
import time
from dataclasses import asdict, dataclass, fields
from typing import Any, Literal, Mapping, Optional

ALGORITHMES = {"sha256": hashlib.sha256, "sha1": hashlib.sha1, "sha512": hashlib.sha512}
ENCODAGES = ("hex", "base64")
FORMES_ENTETE = ("plain", "key_value")
#: Le message signé, dans une liste FERMÉE. `{id}` et `{timestamp}` sont les valeurs
#: reçues (en-tête, ou paire `clé=valeur` de l'en-tête de signature), `{body}` les
#: octets reçus tels quels.
SIGNES = ("body", "timestamp.body", "v0:timestamp:body", "id.timestamp.body")
#: Comment le secret collé devient la clé HMAC. `raw` : ses octets UTF-8, tels quels
#: (GitHub, Stripe — `whsec_` compris —, Slack, Shopify). `whsec_base64` : le
#: `whsec_` retiré, le reste décodé de base64 (Standard Webhooks, Svix).
FORMES_SECRET = ("raw", "whsec_base64")

#: L'écart toléré par défaut entre l'horodatage signé et notre horloge (les deux sens).
TOLERANCE_DEFAUT_S = 300
TOLERANCE_MAX_S = 3600

_NOM_ENTETE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
#: Des en-têtes que la plateforme, un proxy ou le client HTTP posent eux-mêmes : y
#: lire une signature serait lire autre chose que ce que la source a mis.
_ENTETES_INTERDITS = frozenset({"host", "content-length", "content-type", "cookie",
                                "connection", "transfer-encoding", "user-agent"})
_PREFIXE = re.compile(r"^[\x21-\x7e]{0,16}$")
_CLE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


class ParametresInvalides(ValueError):
    """Une description refusée à la POSE, avec ce qui ne va pas — en anglais, comme
    tout ce que la pose rend à l'écran."""


@dataclass(frozen=True)
class ParametresHmac:
    """Comment UNE source signe. Les noms sont ceux de l'API (`hook_auth_params`)."""
    #: L'en-tête qui porte la signature.
    header: str
    algorithm: Literal["sha256", "sha1", "sha512"] = "sha256"
    encoding: Literal["hex", "base64"] = "hex"
    #: Ce qui précède chaque signature dans l'en-tête (`sha256=`, `v0=`, `v1,`).
    prefix: str = ""
    #: `plain` : une ou plusieurs signatures séparées par des espaces, chacune
    #: précédée de `prefix`. `key_value` : des paires `clé=valeur` séparées par des
    #: virgules (`t=…,v1=…,v1=…`) — la signature sous `signature_key`, l'horodatage
    #: sous `timestamp_key`.
    header_format: Literal["plain", "key_value"] = "plain"
    signature_key: Optional[str] = None
    timestamp_key: Optional[str] = None
    signed: Literal["body", "timestamp.body", "v0:timestamp:body",
                    "id.timestamp.body"] = "body"
    #: L'en-tête de l'horodatage (secondes Unix, ou millisecondes si `timestamp_ms`).
    timestamp_header: Optional[str] = None
    timestamp_ms: bool = False
    tolerance_s: int = TOLERANCE_DEFAUT_S
    #: L'en-tête qui identifie la livraison : une retentative du même identifiant
    #: déjà acceptée ne refait pas de déroulé.
    id_header: Optional[str] = None
    secret_format: Literal["raw", "whsec_base64"] = "raw"

    @property
    def horodatee(self) -> bool:
        """La source date-t-elle ses livraisons ? Sans horodatage, une livraison
        capturée garde une signature valide indéfiniment (seul `id_header` la borne)."""
        # SIGNÉ, pas seulement présent : un horodatage hors du message signé se
        # réécrit, et ne borne aucun rejeu (`depuis_dict` le refuse d'ailleurs).
        return "timestamp" in self.signed

    def en_dict(self) -> dict:
        """Ce qui se STOCKE et se SERT : aucun secret n'y est, les valeurs par défaut
        n'y sont pas répétées."""
        defauts = ParametresHmac(header="x")
        return {k: v for k, v in asdict(self).items()
                if k == "header" or v != getattr(defauts, k)}


_CHAMPS = {f.name for f in fields(ParametresHmac)}


def nom_d_entete(nom: Any, champ: str) -> str:
    if not isinstance(nom, str) or not _NOM_ENTETE.match(nom):
        raise ParametresInvalides(
            f"`{champ}` must be an HTTP header name (letters, digits, `-`, ≤ 64).")
    if nom.lower() in _ENTETES_INTERDITS:
        raise ParametresInvalides(f"`{champ}` cannot be `{nom}`: not set by the sender.")
    return nom.lower()


def depuis_dict(d: Any) -> ParametresHmac:
    """Une description reçue (`hook_auth_params`), validée — ou un refus qui dit
    quoi corriger. Une clé inconnue est refusée : ignorée, elle ferait croire à un
    réglage qui ne s'applique pas."""
    if not isinstance(d, dict):
        raise ParametresInvalides("`hook_auth_params` must be an object.")
    inconnues = set(d) - _CHAMPS
    if inconnues:
        raise ParametresInvalides(
            f"unknown key(s) in `hook_auth_params`: {', '.join(sorted(inconnues))}. "
            f"Known: {', '.join(sorted(_CHAMPS))}.")
    v = dict(d)
    v["header"] = nom_d_entete(v.get("header"), "header")
    for champ in ("timestamp_header", "id_header"):
        if v.get(champ) is not None:
            v[champ] = nom_d_entete(v[champ], champ)
    for champ, admis in (("algorithm", tuple(ALGORITHMES)), ("encoding", ENCODAGES),
                         ("header_format", FORMES_ENTETE), ("signed", SIGNES),
                         ("secret_format", FORMES_SECRET)):
        if champ in v and v[champ] not in admis:
            raise ParametresInvalides(f"`{champ}` must be one of: {', '.join(admis)}.")
    if not isinstance(v.get("prefix", ""), str) or not _PREFIXE.match(v.get("prefix", "")):
        raise ParametresInvalides("`prefix` must be ≤ 16 printable characters, no space.")
    for champ in ("signature_key", "timestamp_key"):
        if v.get(champ) is not None and (not isinstance(v[champ], str)
                                         or not _CLE.match(v[champ])):
            raise ParametresInvalides(f"`{champ}` must be a short key such as `v1` or `t`.")
    if not isinstance(v.get("timestamp_ms", False), bool):
        raise ParametresInvalides("`timestamp_ms` must be true or false.")
    tol = v.get("tolerance_s", TOLERANCE_DEFAUT_S)
    if isinstance(tol, bool) or not isinstance(tol, int) or not 1 <= tol <= TOLERANCE_MAX_S:
        raise ParametresInvalides(f"`tolerance_s` must be 1–{TOLERANCE_MAX_S} seconds.")
    p = ParametresHmac(**v)
    if p.header_format == "key_value" and not p.signature_key:
        raise ParametresInvalides("`header_format=key_value` needs `signature_key` (e.g. `v1`).")
    if p.header_format == "plain" and p.timestamp_key:
        raise ParametresInvalides("`timestamp_key` is only read with `header_format=key_value`.")
    if p.timestamp_key and p.timestamp_header:
        raise ParametresInvalides("give `timestamp_key` OR `timestamp_header`, not both.")
    if (p.timestamp_header or p.timestamp_key) and "timestamp" not in p.signed:
        raise ParametresInvalides(
            "a timestamp that is not part of the signed message can be rewritten: it "
            "proves no freshness. Pick a `signed` that includes `timestamp`, or drop "
            "`timestamp_header` / `timestamp_key`.")
    if "timestamp" in p.signed and not (p.timestamp_header or p.timestamp_key):
        raise ParametresInvalides(
            f"`signed={p.signed}` signs a timestamp: set `timestamp_header` "
            "(or `timestamp_key` with `header_format=key_value`).")
    if p.signed.startswith("id.") and not p.id_header:
        raise ParametresInvalides(f"`signed={p.signed}` signs the delivery id: set `id_header`.")
    return p


#: Les fournisseurs connus : des DONNÉES. Chaque entrée est vérifiée contre la
#: documentation publiée de la source (lien) et contre un vecteur calculé hors de
#: notre code (`tests/test_webhook_hmac_generique.py`).
PRESETS: dict[str, ParametresHmac] = {
    # https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries
    # `X-Hub-Signature-256: sha256=<hex>` du corps brut ; `X-GitHub-Delivery` (GUID).
    # Aucun horodatage : rejouable, donc plafond journalier exigé.
    "github": ParametresHmac(header="x-hub-signature-256", prefix="sha256=",
                             id_header="x-github-delivery"),
    # https://docs.stripe.com/webhooks#verify-manually
    # `Stripe-Signature: t=<s>,v1=<hex>[,v1=…][,v0=…]`, signé `{t}.{corps}`, clé = le
    # `whsec_…` TEL QUEL (pas décodé), tolérance par défaut de Stripe : 5 min.
    # Aucun en-tête d'identifiant : l'`id` du corps signé (`runner_hook.
    # _CHEMINS_ID_HMAC`) déduplique.
    "stripe": ParametresHmac(header="stripe-signature", header_format="key_value",
                             signature_key="v1", timestamp_key="t",
                             signed="timestamp.body"),
    # https://api.slack.com/authentication/verifying-requests-from-slack
    # `X-Slack-Signature: v0=<hex>` de `v0:{X-Slack-Request-Timestamp}:{corps}`, 5 min.
    # Aucun en-tête d'identifiant : l'`event_id` du corps signé (`runner_hook.
    # _CHEMINS_ID_HMAC`) déduplique.
    "slack_signature": ParametresHmac(header="x-slack-signature", prefix="v0=",
                                      signed="v0:timestamp:body",
                                      timestamp_header="x-slack-request-timestamp"),
    # https://shopify.dev/docs/apps/build/webhooks/subscribe/https#step-5-verify-the-webhook
    # `X-Shopify-Hmac-Sha256: <base64>` du corps brut ; `X-Shopify-Webhook-Id`.
    # Aucun horodatage SIGNÉ : rejouable, donc plafond journalier exigé.
    "shopify": ParametresHmac(header="x-shopify-hmac-sha256", encoding="base64",
                              id_header="x-shopify-webhook-id"),
}

#: Standard Webhooks décrit par les mêmes paramètres — la preuve que le schéma
#: générique couvre aussi cette forme. Le préréglage `standard_webhooks` garde son
#: code historique (`runner_hook.verifier_signature`) ; ceci sert à le décrire, et
#: à le banc (les deux doivent rendre le même verdict sur le même vecteur).
STANDARD_WEBHOOKS = ParametresHmac(
    header="webhook-signature", encoding="base64", prefix="v1,",
    signed="id.timestamp.body", timestamp_header="webhook-timestamp",
    id_header="webhook-id", secret_format="whsec_base64")


def cle(secret: str, p: ParametresHmac) -> Optional[bytes]:
    """La clé HMAC d'un secret collé, selon `secret_format`. None si le secret n'a
    pas la forme annoncée — c'est ce que la pose refuse."""
    if not secret:
        return None
    if p.secret_format == "raw":
        return secret.encode()
    if not secret.startswith("whsec_"):
        return None
    try:
        brute = base64.b64decode(secret[len("whsec_"):], validate=True)
    except (binascii.Error, ValueError):
        return None
    return brute or None


def _lire(entetes: Mapping[str, str], nom: Optional[str]) -> str:
    """L'en-tête `nom` (insensible à la casse), sans espaces autour ; '' s'il manque."""
    if not nom:
        return ""
    v = entetes.get(nom)
    if v is None and isinstance(entetes, dict):
        v = next((x for k, x in entetes.items() if k.lower() == nom), None)
    return (v or "").strip()


def _decoupe(p: ParametresHmac, valeur: str) -> tuple[list[str], str]:
    """`(signatures reçues, horodatage lu dans l'en-tête de signature)`."""
    if p.header_format == "key_value":
        sigs, ts = [], ""
        for paire in valeur.split(","):
            k, egal, v = paire.strip().partition("=")
            if not egal:
                continue
            if k == p.signature_key:
                sigs.append(v[len(p.prefix):] if p.prefix and v.startswith(p.prefix) else v)
            elif p.timestamp_key and k == p.timestamp_key and not ts:
                ts = v
        return sigs, ts
    return [m[len(p.prefix):] for m in valeur.split() if m.startswith(p.prefix)], ""


def _message(p: ParametresHmac, brut: bytes, ts: str, msg_id: str) -> bytes:
    if p.signed == "body":
        return brut
    if p.signed == "timestamp.body":
        return f"{ts}.".encode() + brut
    if p.signed == "v0:timestamp:body":
        return f"v0:{ts}:".encode() + brut
    return f"{msg_id}.{ts}.".encode() + brut


def _decode(p: ParametresHmac, sig: str) -> bytes:
    try:
        return base64.b64decode(sig, validate=True) if p.encoding == "base64" \
            else bytes.fromhex(sig)
    except (binascii.Error, ValueError):
        return b""


def verifier(secret: str, p: ParametresHmac, entetes: Mapping[str, str], brut: bytes,
             maintenant: Optional[float] = None
             ) -> tuple[Literal["ok", "invalid", "stale"], Optional[str]]:
    """`(verdict, identifiant de livraison)` — la signature d'une livraison selon `p`.

    L'identifiant n'est rendu qu'avec `ok` ou `stale` (une signature VALIDE) : il
    sert à la déduplication, et seul qui détient le secret peut faire accepter une
    livraison. Il n'est signé que pour `signed=id.timestamp.body` ; sinon c'est la
    fenêtre d'horodatage (ou son absence, d'où le plafond exigé) qui borne un rejeu
    sous un autre identifiant."""
    valeur = _lire(entetes, p.header)
    sigs, ts = _decoupe(p, valeur)
    if p.timestamp_header:
        ts = _lire(entetes, p.timestamp_header)
    msg_id = _lire(entetes, p.id_header)
    k = cle(secret, p)
    # Le HMAC est calculé QUOI QU'IL ARRIVE (clé leurre si le secret n'a pas la
    # forme) : un en-tête absent ou mal formé coûte le même calcul qu'un bon.
    attendue = hmac.digest(k or b"\x00" * 32, _message(p, brut, ts, msg_id),
                           ALGORITHMES[p.algorithm])
    valide = False
    for sig in sigs[:8]:
        if hmac.compare_digest(_decode(p, sig), attendue):
            valide = True
    if k is None or not valide or ("timestamp" in p.signed and not ts):
        return "invalid", None
    msg_id = msg_id[:256] or None
    if not p.horodatee:
        return "ok", msg_id
    try:
        horodatage = float(ts)
    except ValueError:
        return "stale", msg_id
    if not math.isfinite(horodatage):
        return "stale", msg_id
    if p.timestamp_ms:
        horodatage /= 1000
    maintenant = time.time() if maintenant is None else maintenant
    if abs(maintenant - horodatage) > p.tolerance_s:
        return "stale", msg_id
    return "ok", msg_id
