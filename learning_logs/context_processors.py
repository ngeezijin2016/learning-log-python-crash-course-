from .models import SiteBanner

def site_banner(request):
    banner = SiteBanner.objects.order_by("-updated_at").first()
    if banner and banner.is_active and banner.message:
        return {"active_site_banner": banner}
    return {"active_site_banner": None}