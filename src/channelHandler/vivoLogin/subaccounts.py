# Copyright (c) 2024 KKeygen & other contributors. SPDX-License-Identifier: GPL-3.0-or-later
"""Import vivo subaccounts without sharing live sessions or saved credentials."""
from channelHandler.subaccounts import SubaccountImport, SubaccountList
from envmgr import genv


class VivoAccountMixin(SubaccountImport):
    @property
    def subaccount_id(self):
        return self.chosenAccount or ""

    def request_subaccounts(self, login_method="", on_complete=None):
        genv.set("GLOB_LOGIN_UUID", self.uuid)

        def parse(response):
            if response is None or response is False or isinstance(response, Exception):
                return response
            if not isinstance(response, dict) or not response.get("openId"):
                return False
            accounts = response.get("subAccounts")
            if not isinstance(accounts, list) or not all(isinstance(a, dict) for a in accounts):
                return False
            choices = [(a.get("subOpenId"), str(a.get("nickName") or "")) for a in accounts]
            credentials = {"cookies": self.vivoLogin.cookies}
            if hasattr(self, "cookieRecords"):
                credentials["cookieRecords"] = self.vivoLogin.cookieRecords
            return SubaccountList("vivo", choices, credentials, context=response,
                                  show_single=not self.crossGames)

        def browser_done(response):
            try:
                result = parse(response)
            except Exception as error:
                result = error
            on_complete(result)

        if on_complete is None:
            return parse(self.vivoLogin.webLogin(self.cookies))
        self.vivoLogin.webLogin(self.cookies, on_complete=browser_done)

    def prepare_subaccount(self, child_id, context):
        if len(context["subAccounts"]) > 1:
            self.crossGames = False
        parent = str(context.get("nickName") or "").strip()
        if parent:
            self.name = f"{parent}-{self.name}"
        genv.set("GLOB_LOGIN_UUID", self.uuid)
        if self._apply_login_data(context, child_id, interactive=False, game_id=self.game_id) is not True:
            return False
        # union/use just issued the selected token. Refresh it only on subsequent logins.
        packet = self.get_uniSdk_data(self.game_id, interactive=False, _session_ready=True)
        if not isinstance(packet, dict):
            return False
        self.cache_unisdk(packet)
        return True
