"""Download a copy of your data, and delete your account.

Money, job and dispute records involve another person, so they can't be erased. Deleting an account therefore anonymises it: the person's name,
contact details, bio, pin, notifications and open posts go, login stops working, and the records the other side needs stay under "Deleted user".
"""
from django.db.models import Q
from django.utils import timezone

from bookings.models import Booking, ClientReview, JobPhoto, JobPost, Review
from catalog.models import Service
from chat.models import Message
from payments.models import balance

from .models import ProfilePost, ProviderProfile, StaffDevice


def name(user):
    return user.get_full_name() or user.username


def export(user):
    """Everything about this person that they supplied or generated. Other people's details (a client's address as seen by a provider) are left out."""
    as_client = Booking.objects.filter(client=user).select_related("provider")
    as_provider = Booking.objects.filter(provider=user).select_related("client")
    data = {
        "exported_at": timezone.now().isoformat(),
        "account": {
            "username": user.username, "name": user.get_full_name(), "email": user.email, "phone": user.phone, "phone_verified": user.phone_verified,
            "role": user.role, "joined": user.date_joined.isoformat(), "has_profile_picture": bool(user.avatar),
            "birth_date": user.birth_date, "gender": user.gender, "education": user.education, "location_base": user.base_location,
            "emergency_contact": [user.emergency_name, user.emergency_phone],
        },
        "profile_post": [{"caption": p.caption, "posted": p.created} for p in ProfilePost.objects.filter(user=user)],
        "calendar": [{"day": a.day, "free": a.free, "reason": a.reason, "from": a.from_time, "to": a.to_time} for a in user.availability.all()],
        "bookings_as_client": [
            {"id": b.pk, "job": b.title, "provider": name(b.provider), "start": b.start, "end": b.end, "price": b.price, "status": b.status,
             "address": b.address, "notes": b.notes} for b in as_client
        ],
        "jobs_as_provider": [
            {"id": b.pk, "job": b.title, "client": name(b.client), "start": b.start, "end": b.end, "price": b.price, "status": b.status} for b in as_provider
        ],
        "job_posts": [
            {"title": p.title, "category": p.category.name, "description": p.description, "start": p.start, "budget": p.budget, "address": p.address,
             "approximate_pin": [p.latitude, p.longitude], "status": p.status} for p in JobPost.objects.filter(client=user).select_related("category")
        ],
        "messages_sent": [{"booking": m.booking_id, "to": m.recipient_id, "text": m.body, "sent": m.created} for m in Message.objects.filter(sender=user)],
        "client_reviews_written": [{"booking": r.booking_id, "rating": r.rating, "comment": r.comment, "written": r.created} for r in ClientReview.objects.filter(booking__provider=user)],
        "reviews_written": [{"booking": r.booking_id, "rating": r.rating, "comment": r.comment, "written": r.created} for r in Review.objects.filter(booking__client=user)],
        "wallet_history": [{"kind": e.kind, "amount": e.amount, "date": e.created, "booking": e.booking_id} for e in user.ledger.all()],
        "payouts": [{"amount": p.amount, "pay_to": p.pay_to, "status": p.status, "requested": p.created} for p in user.payouts.all()],
        "saved_providers": [{"provider": name(r.provider), "saved": r.created} for r in user.saved_providers.select_related("provider")],
        "notifications": [{"text": n.text, "date": n.created} for n in user.notifications.all()],
        "photos_uploaded": [{"booking": p.booking_id, "kind": p.kind, "date": p.created} for p in JobPhoto.objects.filter(uploaded_by=user)],
    }
    profile = ProviderProfile.objects.filter(user=user).first()
    if profile:
        data["provider_profile"] = {"bio": profile.bio, "city": profile.city, "approved": profile.approved, "approximate_pin": [profile.latitude, profile.longitude]}
        data["services"] = [
            {"title": s.title, "description": s.description, "active": s.active, "packages": [{"name": p.name, "price": p.price, "minutes": p.duration_minutes} for p in s.packages.all()]}
            for s in Service.objects.filter(provider=user)
        ]
    return data


def blockers(user):
    """Reasons the account can't be deleted yet, in plain words. Empty means it can."""
    reasons = []
    if user.is_staff:
        reasons.append("Staff accounts can't be deleted here. Ask another admin to remove staff access first.")
    if Booking.objects.filter(Q(client=user) | Q(provider=user), status__in=Booking.BLOCKING).exists():
        reasons.append("You still have jobs that aren't finished. Finish, cancel or settle them first.")
    if user.payouts.filter(status="requested").exists():
        reasons.append("A payout request is still waiting to be paid.")
    left = balance(user)
    if left > 0:
        reasons.append(f"Your wallet still holds ₱{left:.2f}. Providers can request a payout and wait until it's paid. Clients should contact us to get it back.")
    return reasons


def anonymise(user):
    """Call inside a transaction, after blockers() came back empty."""
    user.username, user.first_name, user.last_name = f"deleted-{user.pk}", "Deleted user", ""
    user.avatar.delete(save=False)
    for post in ProfilePost.objects.filter(user=user):
        post.image.delete(save=False)
        post.delete()
    user.availability.all().delete()
    user.saved_providers.all().delete()
    user.saved_by.all().delete()
    user.birth_date, user.gender, user.education, user.base_location, user.emergency_name, user.emergency_phone = None, "", "", "", "", ""
    user.email = user.phone = user.phone_code_hash = ""
    user.email_verified = user.phone_verified = False
    user.phone_code_expires, user.phone_code_sent = None, None
    user.is_active = False
    user.set_unusable_password()
    user.save()
    for p in ProviderProfile.objects.filter(user=user):
        p.id_photo.delete(save=False)
        p.bio, p.city, p.latitude, p.longitude, p.approved, p.id_photo = "", "", None, None, False, ""
        p.save()
    for s in Service.objects.filter(provider=user):
        s.photo.delete(save=False)
        s.active, s.description, s.photo = False, "", ""
        s.save()
    user.notifications.all().delete()
    JobPost.objects.filter(client=user, status=JobPost.Status.OPEN).delete()
    StaffDevice.objects.filter(user=user).delete()
