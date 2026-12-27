# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in batch import for manual channel adapters."""
from abc import ABC, abstractmethod
from collections import Counter
from contextvars import copy_context
import copy
from dataclasses import dataclass
import threading
from uuid import uuid4


@dataclass(repr=False)
class SubaccountList:
    """The credentials seed contains restorable parent fields only, never live clients."""
    provider: str
    choices: list[tuple[str, str]]  # Stable child ID and display name.
    credentials: dict
    context: object = None  # Transient provider response for issuing child credentials.
    show_single: bool = True

    def select(self, owner):
        ids = [key for key, _ in self.choices]
        if (not ids or any(not isinstance(key, str) or not key.strip() for key in ids)
                or len(ids) != len(set(ids))):
            raise ValueError("渠道返回的小号标识无效或重复")
        names = [name.strip() or f"默认账号 {i}" for i, (_, name) in enumerate(self.choices, 1)]
        counts = Counter(names)
        choices = [(key, f"{name}（{i}）" if counts[name] > 1 else name)
                   for i, (key, name) in enumerate(zip(ids, names), 1)]
        if len(choices) == 1 and not self.show_single:
            return choices
        return select_accounts(owner, self.provider, choices)


class SubaccountImport(ABC):
    """Adapters own discovery, saved identity and issuing credentials for one child."""

    @property
    @abstractmethod
    def subaccount_id(self) -> str:
        """Return the persisted binding, or an empty string for an unbound legacy row."""

    @abstractmethod
    def request_subaccounts(self, login_method="", on_complete=None):
        """Return a SubaccountList or deliver it on the UI thread after parent login."""

    @abstractmethod
    def prepare_subaccount(self, child_id, context):
        """Bind this row and cache its game credentials. Return True only on success."""

    def request_import_login(self, login_method="", on_complete=None):
        def received(result):
            try:
                if isinstance(result, SubaccountList):
                    choices = result.select(self)
                    if not choices:
                        result = None
                    elif on_complete is None:
                        return self._prepare_import_records(result, choices)
                    else:
                        run_worker(lambda: self._prepare_import_records(result, choices), on_complete)
                        return None
                elif result is not None and result is not False and not isinstance(result, Exception):
                    raise ValueError("渠道未返回有效的小号列表")
            except Exception as error:
                if on_complete is None:
                    raise
                result = error
            return on_complete(result) if on_complete else result

        if on_complete is None:
            return received(self.request_subaccounts(login_method=login_method))
        self.request_subaccounts(login_method=login_method, on_complete=received)

    def _prepare_import_records(self, accounts, choices):
        # Snapshot before the first child can rotate cookies or other parent credentials.
        seed = copy.deepcopy(dict(accounts.credentials, login_info=self.login_info,
                                  game_id=self.game_id, user_info=self.user_info,
                                  ext_info=self.ext_info, device_info=self.device_info))
        records = []
        for child_id, label in choices:
            record = self
            if records:
                data = copy.deepcopy(seed)
                code = uuid4().hex
                data["login_info"]["code"] = code
                data["uuid"] = self.uuid.removesuffix(self.login_info["code"]) + code
                record = type(self).from_dict(data)
            record.name = label
            success = record.prepare_subaccount(child_id, accounts.context)
            if success is not True:
                return None if success is None else False
            if record.subaccount_id != child_id:
                raise ValueError("渠道返回的小号与所选小号不匹配")
            records.append(record)
        return records


def run_worker(operation, deliver):
    import app_state
    context = copy_context()

    def worker():
        try:
            result = context.run(operation)
        except Exception as error:
            result = error
        app_state.run_on_main_thread(lambda: deliver(result))

    threading.Thread(target=worker, name="subaccount-import", daemon=True).start()


def select_accounts(owner, provider, accounts):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (
        QApplication, QDialog, QDialogButtonBox, QLabel, QListWidget,
        QListWidgetItem,
    )
    from native_ui.dialogs import configure_account_list, dialog_layout, primary_button

    app_inst = QApplication.instance()
    if app_inst is None:
        import sys
        app_inst = QApplication(sys.argv)
    dialog = QDialog(QApplication.activeWindow())
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setWindowTitle(f"保存 {provider} 小号")
    layout = dialog_layout(dialog)
    hint = QLabel(f"当前游戏返回 {len(accounts)} 个小号。勾选要保存的小号（可多选），每个小号将单独显示在登录页。")
    hint.setWordWrap(True)
    layout.addWidget(hint)
    lst = QListWidget(dialog)
    configure_account_list(lst, len(accounts))
    for index, (_, label) in enumerate(accounts):
        item = QListWidgetItem(label, lst)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if index == 0 else Qt.CheckState.Unchecked)
    lst.setCurrentRow(0)
    layout.addWidget(lst)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.layout().setSpacing(8)
    ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
    primary_button(ok)
    ok.setText("保存所选小号")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    lst.itemChanged.connect(lambda _: ok.setEnabled(any(
        lst.item(i).checkState() == Qt.CheckState.Checked for i in range(lst.count()))))
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    owner._active_dialog = dialog
    def foreground():
        if owner._active_dialog is dialog:
            dialog.raise_()
            dialog.activateWindow()
    QTimer.singleShot(0, foreground)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return [account for index, account in enumerate(accounts)
                if lst.item(index).checkState() == Qt.CheckState.Checked]
    finally:
        owner._active_dialog = None
        dialog.deleteLater()
