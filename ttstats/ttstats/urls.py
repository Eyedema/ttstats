"""
URL configuration for ttstats project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
import os

from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView

from pingpong.views import CustomLoginView, ManifestView, OfflinePageView, ServiceWorkerView

# Admin URL can be customized via environment variable for security
# Set ADMIN_URL to a random string in production (e.g., 'secret-admin-abc123/')
ADMIN_URL = os.environ.get('ADMIN_URL', 'admin/')

urlpatterns = [
    path('', RedirectView.as_view(url='pingpong/', permanent=False)),
    path(ADMIN_URL, admin.site.urls),
    path('accounts/login/', CustomLoginView.as_view(), name='login'),
    path('accounts/', include('django.contrib.auth.urls')),
    path('pingpong/', include('pingpong.urls')),
    # PWA. Both must be at the root: a service worker's scope defaults to the
    # path it was served from, so a worker under /static/ or /pingpong/ could
    # never control the whole site. Serving from / gives it scope /.
    path('sw.js', ServiceWorkerView.as_view(), name='service_worker'),
    path('manifest.webmanifest', ManifestView.as_view(), name='manifest'),
    # Precached by the worker and shown in place of an unsaved /pingpong/ page
    # with no network (KAN-137). Outside /pingpong/ so the worker never claims it.
    path('offline/', OfflinePageView.as_view(), name='offline_page'),
    # WebAuthn URLs (must be at root level for namespace to work)
    path('webauthn/', include(('django_otp_webauthn.urls', 'otp_webauthn'))),
]

# The app's own error pages (KAN-183), used only with DEBUG off (the 403 always).
# The expired-form page is CSRF_FAILURE_VIEW in settings/base.py.
handler403 = 'pingpong.error_views.permission_denied'
handler404 = 'pingpong.error_views.page_not_found'
handler500 = 'pingpong.error_views.server_error'
