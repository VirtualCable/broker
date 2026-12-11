#
# Copyright (c) 2026 Virtual Cable S.L.
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without modification,
# are permitted provided that the following conditions are met:
#
#    * Redistributions of source code must retain the above copyright notice,
#      this list of conditions and the following disclaimer.
#    * Redistributions in binary form must reproduce the above copyright notice,
#      this list of conditions and the following disclaimer in the documentation
#      and/or other materials provided with the distribution.
#    * Neither the name of Virtual Cable S.L. nor the names of its contributors
#      may be used to endorse or promote products derived from this software
#      without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
Author: Adolfo Gómez, dkmaster at dkmon dot com
"""

import typing

from django.http import HttpResponse
from django.urls import reverse

from ..utils.web import test


class AdminGuiAccessTest(test.WEBTestCase):
    """
    Regression tests for the access control of the admin GUI entrypoint
    (``uds/admin/views.index``, served at ``/uds/adm/``).

    Historically the view was protected with ``weblogin_required(admin=True)``,
    i.e. "admin or staff". When it was refactored to role-based checks it
    accidentally became ``role=Role.ADMIN`` (admins only), locking staff
    members out of the admin GUI with a 403 even though the frontend guard
    (``gui/admin`` ``AuthGuard``) and the web config (``configjs``) treat
    staff members as allowed. It was fixed back to ``role=Role.STAFF``
    (inclusive semantics: STAFF and ADMIN pass, plain users do not).

    These tests pin that contract so the regression does not come back.
    Note the admin HTML shell itself grants no privileges: every REST
    endpoint keeps enforcing its own role/IP checks server-side.
    """

    ADMIN_URL: typing.Final[str] = reverse("uds.admin.views.index")

    def get_admin(self) -> HttpResponse:
        return typing.cast("HttpResponse", self.client.get(self.ADMIN_URL))

    def test_admin_can_load_admin_gui(self) -> None:
        self.login(self.admins[0])
        response = self.get_admin()
        self.assertContains(response, "<uds-root>", status_code=200)

    def test_staff_can_load_admin_gui(self) -> None:
        # The regression: staff members must be able to load the admin GUI
        self.login(self.staffs[0])
        response = self.get_admin()
        self.assertContains(response, "<uds-root>", status_code=200)

    def test_plain_user_cannot_load_admin_gui(self) -> None:
        self.login(self.plain_users[0])
        response = self.get_admin()
        self.assertEqual(response.status_code, 403)

    def test_anonymous_is_redirected_to_login(self) -> None:
        response = self.get_admin()
        self.assertRedirects(response, reverse("page.login"), status_code=302, target_status_code=200)
