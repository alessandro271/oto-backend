"""Le texte des mails d'effacement d'org (`docs/effacement-d-org.md`), rendu tel qu'il part.

Le cycle (`tests/effacement/test_cycle_effacement.py`) remplace l'envoi : il ne lit pas
le texte. Ici, les deux langues et les deux origines (le titulaire, un opérateur) :

- le délai est celui qu'on passe, et il court depuis la CONFIRMATION ;
- le compte du destinataire n'est annoncé supprimé que s'il n'a pas d'autre org
  (`effacement.perimetre` : seuls partent les membres dont c'est la seule org) ;
- l'annulation passe par les réglages de l'org (`op=cancel`, un admin), jamais par une
  réponse au mail : aucun `reply_to` ne part, l'expéditeur ne sait pas annuler ;
- la suspension coupe l'accès des MEMBRES, pas celui d'un admin aux réglages, d'où
  « ses membres n'y ont plus accès » et non « plus personne » ;
- l'anglais dit « organization », comme le tableau de bord ; la famille reste en
  minuscules.
"""
from __future__ import annotations

import dataclasses

import pytest

from oto_mcp import email_templates as T

_DELAI = 7
_URL = "https://app.exemple.test/erasure/jeton"


@pytest.fixture
def envoyes(monkeypatch):
    marque = dataclasses.replace(T._charte._NEUTRE, slug="banc", nom="Banc", langue="")
    monkeypatch.setattr(T._charte, "marque", lambda slug: marque)
    lettres: list[dict] = []
    monkeypatch.setattr(T, "_envoyer", lambda m, to, subject, html: lettres.append(
        {"to": to, "subject": subject, "html": html}) or True)
    return lettres


def _confirmation(envoyes, locale, par_operateur, org="Acme & Co"):
    assert T.send_org_erasure_confirm_email(
        "titulaire@exemple.test", org_name=org, confirm_url=_URL, delai_jours=_DELAI,
        par_operateur=par_operateur, locale=locale)
    return envoyes[-1]


@pytest.mark.parametrize("par_operateur", [True, False])
def test_confirmation_en_francais(envoyes, par_operateur):
    lettre = _confirmation(envoyes, "fr", par_operateur)
    html = lettre["html"]
    assert lettre["subject"] == "confirmez la suppression définitive de Acme & Co"
    assert "Acme &amp; Co" in html
    assert ("nous avons reçu une demande" in html) is par_operateur
    assert ("un administrateur de <strong>Acme &amp; Co</strong> a demandé" in html) \
        is not par_operateur
    assert "vous avez demandé" not in html
    assert "l'organisation est suspendue : ses membres n'y ont plus accès" in html
    assert "plus personne n'y a accès" not in html
    assert f"{_DELAI} jours plus tard" in html
    assert "projets, tableaux, processus, agents" in html
    assert "y compris le vôtre s'il n'appartient à aucune autre organisation" in html
    assert "le vôtre compris" not in html
    assert ("un administrateur peut annuler l'effacement depuis les réglages de "
            f"l'organisation, dans les {_DELAI} jours qui suivent votre confirmation") in html
    assert "répondez à ce mail" not in html.lower()
    assert "nous annulerons" not in html
    assert f'href="{_URL}"' in html and "vérifier et confirmer" in html


@pytest.mark.parametrize("par_operateur", [True, False])
def test_confirmation_en_anglais(envoyes, par_operateur):
    lettre = _confirmation(envoyes, "en", par_operateur)
    html = lettre["html"]
    assert lettre["subject"] == "confirm the permanent deletion of Acme & Co"
    assert ("we received a request" in html) is par_operateur
    assert ("an administrator of <strong>Acme &amp; Co</strong> asked" in html) \
        is not par_operateur
    assert "you asked" not in html
    assert "the organization is suspended: its members can no longer access it" in html
    assert "nobody can access it" not in html
    assert f"{_DELAI} days later" in html
    assert "projects, tables, processes, agents" in html
    assert "yours too if it belongs to no other organization" in html
    assert "yours included" not in html
    assert ("an administrator can cancel the deletion from the organization settings, "
            f"within {_DELAI} days of your confirmation") in html
    assert "reply to this email" not in html.lower()
    assert "workspace" not in html.lower()
    assert f'href="{_URL}"' in html and "review and confirm" in html


@pytest.mark.parametrize("locale, sujet", [
    ("fr", "votre organisation a été supprimée"),
    ("en", "your organization has been deleted"),
])
def test_fin_sans_nom_d_org(envoyes, locale, sujet):
    assert T.send_org_erasure_done_email("titulaire@exemple.test", org_name=None,
                                         locale=locale)
    assert envoyes[-1]["subject"] == sujet
    assert "workspace" not in envoyes[-1]["html"].lower()
