"""
Texts shown for the user's appraisal of a job's final LoRA.

Presentation only, no widget: it turns a status, a date and the result of
checking the file (see src.managers.lora_assessment) into the words the
windows display. One rule governs the wording: **"identique" is used only
for a verified SHA-256**. A size-and-date match is worded "taille et date
inchangées (contenu non revérifié)"; it is a quick check, never a proof of
identical content.
"""

import time
from typing import Optional

from src.managers.lora_assessment import (
    ASSESSMENT_EVALUATING,
    ASSESSMENT_NONE,
    ASSESSMENT_UNSATISFACTORY,
    ASSESSMENT_VALIDATED,
    CHECK_CONTENT_VERIFIED,
    CHECK_DATE_DIFFERS,
    CHECK_MISSING,
    CHECK_MODIFIED,
    CHECK_QUICK_OK,
    CHECK_UNVERIFIABLE,
    normalise_status,
)

STATUS_LABELS = {
    ASSESSMENT_NONE: "Non évalué",
    ASSESSMENT_EVALUATING: "Évaluation en cours",
    ASSESSMENT_VALIDATED: "Validé",
    ASSESSMENT_UNSATISFACTORY: "Insatisfaisant",
}

# What an appraisal is not. Shown wherever a decision is made.
APPRAISAL_MEANING = (
    "Cette appréciation est la vôtre. Elle ne signifie ni « sauvegardé », ni « inutile pour "
    "reprendre un entraînement », ni « suppression autorisée » : elle ne change la protection "
    "d'aucun fichier."
)

QUICK_CHECK_ONLY = "taille et date inchangées (contenu non revérifié)"


def status_label(status) -> str:
    return STATUS_LABELS[normalise_status(status)]


def format_date(timestamp) -> str:
    if not timestamp:
        return "date non renseignée"
    return time.strftime("%d/%m/%Y", time.localtime(timestamp))


def describe_appraisal(
    status,
    at: float,
    check: str,
    detail: str = "",
    verified_at: Optional[float] = None,
    short: bool = False,
) -> str:
    """The full sentence (or, with `short`, the compact cell text) for an
    appraisal and what looking at the file again gave. `verified_at` is the
    moment the SHA-256 was recomputed, for a verified content."""
    status = normalise_status(status)
    if status == ASSESSMENT_NONE:
        return STATUS_LABELS[ASSESSMENT_NONE]
    head = f"{STATUS_LABELS[status]} le {format_date(at)}"

    if check == CHECK_QUICK_OK:
        return f"{head} · " + ("contrôle rapide" if short else QUICK_CHECK_ONLY)
    if check == CHECK_DATE_DIFFERS:
        return f"{head} · " + (
            "date différente" if short
            else "taille égale, date du fichier différente (contenu non revérifié)"
        )
    if check == CHECK_CONTENT_VERIFIED:
        if short:
            return f"{head} · SHA-256 vérifié"
        when = f" à l'analyse de {time.strftime('%H:%M', time.localtime(verified_at))}" if verified_at else ""
        return f"{head} · contenu identique (SHA-256 vérifié{when}), date du fichier différente"
    if check == CHECK_MODIFIED:
        return f"{head} · fichier modifié depuis la décision"
    if check == CHECK_MISSING:
        return f"{head} · fichier introuvable" + (f" ({detail})" if detail and not short else "")
    if check == CHECK_UNVERIFIABLE:
        if short:
            return f"{head} · non vérifiable"
        return f"{head} · vérification du contenu impossible" + (f" : {detail}" if detail else "")
    return head
