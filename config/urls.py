"""Root URL configuration for the platform."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import index, sitemap
from django.urls import include, path

from portal import views as portal_views

from core import views as core_views
from dashboard.views import auth as dashboard_auth
from core.sitemaps import (
    BlogPostSitemap,
    CategorySitemap,
    PageSitemap,
    ProductSitemap,
)

sitemaps = {
    "products": ProductSitemap,
    "categories": CategorySitemap,
    "blog": BlogPostSitemap,
    "pages": PageSitemap,
}

urlpatterns = [
    # Before the admin's own pages: its sign-in form has no attempt limit.
    path("admin/login/", dashboard_auth.admin_login_view),
    path("admin/", admin.site.urls),
    path("sitemap.xml", index, {"sitemaps": sitemaps}, name="sitemap-index"),
    path(
        "sitemap-<section>.xml",
        sitemap,
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    # The site opens on the signed-in person's dashboard; the online store lives under /store/.
    path("", core_views.landing_view, name="home"),
    path("manifest.webmanifest", core_views.manifest_view, name="manifest"),
    path("", include("core.urls")),
    path("accounts/", include("accounts.urls")),
    path("marketing/", include("marketing.urls")),
    path("store/", include("cms.urls")),
    path("shop/", include("catalog.urls")),
    path("cart/", include("cart.urls")),
    path("checkout/", include("checkout.urls")),
    path("orders/", include("orders.urls")),
    path("payments/", include("payments.urls")),
    path("reports/", include("reports.urls")),
    path("dashboard/", include("dashboard.urls")),
    path("indiapost/", include("indiapost.urls")),
    path("returns/", include("returns.urls")),
    path("portal/", include("portal.urls")),
    path("r/<str:code>/", portal_views.referral, name="referral"),
    path("api/v1/", include("api.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0])
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
