from .models import AuditEntry


def log(actor, action, target, detail=""):
    """Record a staff action. actor may be None for the server itself (management commands)."""
    AuditEntry.objects.create(actor=actor, actor_name=actor.username if actor else "system", action=action, target=target[:200], detail=detail[:500])
