from .models import SiteBanner


def site_banner(request):
    banner = SiteBanner.objects.filter(is_active=True).order_by("-updated_at").first()
    return {"active_site_banner": banner}