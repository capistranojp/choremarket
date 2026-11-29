from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from bookings.models import Booking
from config.pagination import paginate
from notifications.service import notify

from notifications.models import Notification

from .forms import MessageForm
from .models import Message


def _booking_for(user, pk):
    """The booking, if this user is its client or provider and chat has opened. Anyone else gets a 403."""
    booking = get_object_or_404(Booking.objects.select_related("provider", "client"), pk=pk)
    if user not in (booking.client, booking.provider):
        raise PermissionDenied
    if not booking.chat_visible:
        raise Http404("Chat opens after the provider accepts the booking.")
    return booking


def _mark_read(user, booking, shown):
    """Mark as read only the messages that were actually put on the page, so one arriving mid-request stays unread."""
    ids = [m.pk for m in shown if m.sender_id != user.pk and not m.read]
    Message.objects.filter(pk__in=ids).update(read=True)
    Notification.objects.filter(user=user, url=reverse("chat:thread", args=[booking.pk]), read=False).update(read=True)


@login_required
def inbox(request):
    qs = Booking.objects.filter(Q(client=request.user) | Q(provider=request.user), status__in=Booking.CHAT_VISIBLE)
    qs = qs.select_related("provider", "client").prefetch_related("messages")
    qs = qs.annotate(unread=Count("messages", filter=Q(messages__read=False) & ~Q(messages__sender=request.user))).order_by("-start", "-pk")  # aggregates drop the default ordering, and pagination needs a stable one
    page, query = paginate(request, qs)
    return render(request, "chat/inbox.html", {"threads": [(b, b.messages.last()) for b in page], "page": page, "query": query})


@login_required
def thread(request, pk):
    booking = _booking_for(request.user, pk)
    form = MessageForm(request.POST or None)
    if request.method == "POST" and booking.status in Booking.CHAT_OPEN and form.is_valid():
        msg = form.save(commit=False)
        msg.booking, msg.sender = booking, request.user
        msg.save()
        other = booking.client if request.user == booking.provider else booking.provider
        notify(other, f"New message from {request.user.get_full_name() or request.user.username}.", reverse("chat:thread", args=[pk]), collapse=True)
        return redirect("chat:thread", pk=pk)
    other = booking.client if request.user == booking.provider else booking.provider
    shown = list(booking.messages.select_related("sender"))
    _mark_read(request.user, booking, shown)
    return render(request, "chat/thread.html", {"booking": booking, "form": form, "other": other, "open_statuses": Booking.CHAT_OPEN, "messages_list": shown})


@login_required
def messages_partial(request, pk):
    """Polled by HTMX every few seconds to refresh the conversation."""
    booking = _booking_for(request.user, pk)
    shown = list(booking.messages.select_related("sender"))
    _mark_read(request.user, booking, shown)
    return render(request, "chat/_messages.html", {"messages_list": shown})
