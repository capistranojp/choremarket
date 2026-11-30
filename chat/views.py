from django.contrib.auth.decorators import login_required
from django.contrib import messages as flash
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts import throttle
from accounts.models import User
from bookings.models import Booking
from config.pagination import paginate
from notifications.service import notify

from notifications.models import Notification

from .forms import MessageForm
from .models import Message

DIRECT_PER_HOUR = 40  # open messaging: a cap per sender, so it cannot be used to flood someone


def _booking_for(user, pk):
    """The booking, if this user is its client or provider and chat has opened. Anyone else gets a 403."""
    booking = get_object_or_404(Booking.objects.select_related("provider", "client"), pk=pk)
    if user not in (booking.client, booking.provider):
        raise PermissionDenied
    if not booking.chat_visible:
        raise Http404("Chat opens after the provider accepts the booking.")
    return booking


def _mark_read(user, url, shown):
    """Mark as read only the messages that were actually put on the page, so one arriving mid-request stays unread."""
    ids = [m.pk for m in shown if m.sender_id != user.pk and not m.read]
    Message.objects.filter(pk__in=ids).update(read=True)
    Notification.objects.filter(user=user, url=url, read=False).update(read=True)


def _direct_qs(me, other):
    return Message.objects.filter(booking__isnull=True).filter(Q(sender=me, recipient=other) | Q(sender=other, recipient=me))


def _items(user, request):
    """Left-hand list: every direct conversation and every booking chat, newest first. Also returns the page of booking chats."""
    qs = Booking.objects.filter(Q(client=user) | Q(provider=user), status__in=Booking.CHAT_VISIBLE)
    qs = qs.select_related("provider", "client").prefetch_related("messages")
    qs = qs.annotate(unread=Count("messages", filter=Q(messages__read=False) & ~Q(messages__sender=user))).order_by("-start", "-pk")  # aggregates drop the default ordering, and pagination needs a stable one
    page, query = paginate(request, qs)
    threads = [(b, b.messages.last()) for b in page]
    items = [{"url": reverse("chat:thread", args=[b.pk]), "other": b.provider if user == b.client else b.client, "sub": b.title, "last": last, "unread": b.unread, "when": last.created if last else b.start, "key": f"b{b.pk}"} for b, last in threads]
    mine = Message.objects.filter(booking__isnull=True).filter(Q(sender=user) | Q(recipient=user)).select_related("sender", "recipient").order_by("-created", "-id")
    seen = {}
    for m in mine[:300]:  # newest first, so the first message of each pair is the last one of that conversation
        other = m.recipient if m.sender_id == user.pk else m.sender
        seen.setdefault(other.pk, {"url": reverse("chat:direct", args=[other.pk]), "other": other, "sub": "", "last": m, "unread": 0, "when": m.created, "key": f"d{other.pk}"})
        if m.recipient_id == user.pk and not m.read:
            seen[other.pk]["unread"] += 1
    items += seen.values()
    items.sort(key=lambda i: i["when"], reverse=True)
    return items, threads, page, query


def _render(request, template, **ctx):
    items, threads, page, query = _items(request.user, request)
    return render(request, template, {"items": items, "threads": threads, "page": page, "query": query, **ctx})


@login_required
def inbox(request):
    return _render(request, "chat/inbox.html")


@login_required
def thread_list(request):
    """The list on its own, refreshed by HTMX so new messages and counts show up without a reload."""
    return _render(request, "chat/_list.html", active=request.GET.get("active", ""))


def _send(request, form, make, url, other):
    msg = form.save(commit=False)
    msg.sender = request.user
    make(msg)
    msg.save()
    notify(other, f"New message from {request.user.get_full_name() or request.user.username}.", url, collapse=True)


@login_required
def thread(request, pk):
    booking = _booking_for(request.user, pk)
    other = booking.client if request.user == booking.provider else booking.provider
    form = MessageForm(request.POST or None)
    here = reverse("chat:thread", args=[pk])
    if request.method == "POST" and booking.status in Booking.CHAT_OPEN and form.is_valid():
        _send(request, form, lambda m: setattr(m, "booking", booking), reverse("chat:thread", args=[pk]), other)
        return redirect("chat:thread", pk=pk)
    shown = list(booking.messages.select_related("sender"))
    _mark_read(request.user, here, shown)
    return _render(request, "chat/thread.html", booking=booking, form=form, other=other, can_send=booking.status in Booking.CHAT_OPEN, messages_list=shown, poll_url=reverse("chat:messages", args=[pk]), active=f"b{pk}")


@login_required
def messages_partial(request, pk):
    """Polled by HTMX every few seconds to refresh the conversation."""
    booking = _booking_for(request.user, pk)
    shown = list(booking.messages.select_related("sender"))
    _mark_read(request.user, reverse("chat:thread", args=[pk]), shown)
    return render(request, "chat/_messages.html", {"messages_list": shown})


def _other(request, pk):
    other = get_object_or_404(User, pk=pk, is_active=True)
    if other == request.user:
        raise Http404
    return other


@login_required
def direct(request, pk):
    """Anyone can write to anyone. No booking needed."""
    other = _other(request, pk)
    form = MessageForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if throttle.blocked(f"dm:{request.user.pk}", DIRECT_PER_HOUR):
            flash.error(request, "You have sent a lot of messages in the last hour. Please wait a little.")
        else:
            throttle.record(f"dm:{request.user.pk}", throttle.HOUR)
            _send(request, form, lambda m: setattr(m, "recipient", other), reverse("chat:direct", args=[request.user.pk]), other)
        return redirect("chat:direct", pk=pk)
    shown = list(_direct_qs(request.user, other).select_related("sender"))
    _mark_read(request.user, reverse("chat:direct", args=[other.pk]), shown)
    return _render(request, "chat/thread.html", booking=None, form=form, other=other, can_send=True, messages_list=shown, poll_url=reverse("chat:direct_messages", args=[pk]), active=f"d{pk}")


@login_required
def direct_messages(request, pk):
    other = _other(request, pk)
    shown = list(_direct_qs(request.user, other).select_related("sender"))
    _mark_read(request.user, reverse("chat:direct", args=[other.pk]), shown)
    return render(request, "chat/_messages.html", {"messages_list": shown})
