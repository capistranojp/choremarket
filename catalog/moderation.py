"""Word list for requests and service listings we do not allow in the Philippines or on this platform."""
import re

# shortcut: a word list only catches the obvious (and misses spelling tricks). The "Other" category adds human review on top; extend this list from what staff reject.
PROHIBITED = re.compile(
    r"\b(?:shabu|marijuana|cannabis|cocaine|meth|ecstasy|illegal drugs?|drug (?:deal|run|pusher)"
    r"|escort|sexual|nude|nudes|porn|sex|girlfriend for rent|boyfriend for rent|sugar (?:daddy|mommy)|happy ending|bold show"
    r"|guns?|firearms?|explosives?|bombs?|ammo|ammunition"
    r"|sabong|online casino|illegal gambling"
    r"|take my exam|take my online exam|do my exam|write my thesis|do my thesis|ghostwrit\w*|cheat on (?:an? )?exam"
    r"|fake (?:id|ids|document|documents|diploma|nbi|passport|certificate|receipt)|forge\w*"
    r"|scam|phishing|hack(?:ing)? (?:an? |his |her |their )?(?:account|phone|facebook|gcash)"
    r"|stalk\w*|spy on|track (?:my|his|her) (?:wife|husband|partner|ex)|follow (?:my|his|her) (?:wife|husband|partner|ex)"
    r"|harass\w*|threaten\w*|hitman|kill|beat up|hurt (?:him|her|someone)|revenge"
    r"|traffick\w*|child labor|minors? for (?:work|sex))\b",
    re.IGNORECASE,
)

REFUSAL = "This request looks like something we don't allow on this platform, so it can't be posted. See the Terms. If you think this is a mistake, rephrase it or contact support."


def prohibited(*texts):
    from .models import BlockedTerm

    if any(PROHIBITED.search(t or "") for t in texts):
        return True
    terms = list(BlockedTerm.objects.values_list("term", flat=True))  # a small table, read on each check so admin edits apply at once
    if not terms:
        return False
    extra = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b", re.IGNORECASE)
    return any(extra.search(t or "") for t in texts)
