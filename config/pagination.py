from django.core.paginator import Paginator


def paginate(request, items, size=10):
    """Return (page, query). Bad or out-of-range page numbers fall back to the nearest valid page.
    `query` is the current query string without `page`, for building pager links that keep the filters."""
    page = Paginator(items, size).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return page, query.urlencode()
