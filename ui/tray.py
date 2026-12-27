"""HELION — Zero-Dependency GNOME StatusNotifierItem (SNI) + DBusMenu Top-Bar Tray.

Uses `gi.repository.Gio` (preinstalled on Fedora 45) to register
`org.kde.StatusNotifierItem` + `com.canonical.dbusmenu` on the session D-Bus so
HELION appears next to Wi-Fi, Sound & Battery in GNOME Top Bar (via AppIndicator).
Gracefully degrades to a no-op if no session bus or StatusNotifierWatcher exists.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent

SNI_INTROSPECTION_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

DBUSMENU_INTROSPECTION_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="Status" type="s" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
  </interface>
</node>
"""


def _resolve_icon_info() -> tuple[str, str]:
    if Path("/usr/share/icons/hicolor/scalable/apps/helion.svg").is_file():
        return ("helion", "")
    for p in (Path("/opt/helion/packaging/helion.svg"), REPO_ROOT / "packaging" / "helion.svg"):
        if p.is_file():
            return ("helion", str(p.parent))
    return ("utilities-system-monitor", "")


def is_watcher_available() -> bool:
    """Return True if org.kde.StatusNotifierWatcher is currently owned on the session D-Bus."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        return bool(res.unpack()[0])
    except Exception:
        return False


class HelionTrayIndicator:
    """Session D-Bus StatusNotifierItem tray indicator for GNOME Top Bar."""

    def __init__(
        self,
        *,
        on_toggle_window: Callable[[], None],
        on_profile: Callable[[str], None],
        on_toggle_game_boost: Callable[[], None],
        on_toggle_battery_guard: Callable[[], None],
        on_quit: Callable[[], None],
        get_summary: Callable[[], Dict[str, Any]],
    ) -> None:
        self._on_toggle_window = on_toggle_window
        self._on_profile = on_profile
        self._on_toggle_game_boost = on_toggle_game_boost
        self._on_toggle_battery_guard = on_toggle_battery_guard
        self._on_quit = on_quit
        self._get_summary = get_summary

        self._bus: Any = None
        self._bus_name_id: int = 0
        self._sni_reg_id: int = 0
        self._menu_reg_id: int = 0
        self._timer_id: int = 0
        self._revision: int = 1
        self._status_line: str = "HELION · PHN16-73 Ready"
        self._active: bool = False
        self._icon_name, self._icon_theme_path = _resolve_icon_info()

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> bool:
        if self._active:
            return True
        try:
            from gi.repository import Gio, GLib
        except Exception:
            return False

        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            return False

        sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_INTROSPECTION_XML).interfaces[0]
        menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_INTROSPECTION_XML).interfaces[0]

        bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        try:
            self._sni_reg_id = self._bus.register_object(
                "/StatusNotifierItem",
                sni_info,
                self._on_sni_method,
                self._on_sni_get_prop,
                None,
            )
            self._menu_reg_id = self._bus.register_object(
                "/MenuBar",
                menu_info,
                self._on_menu_method,
                self._on_menu_get_prop,
                None,
            )
            self._bus_name_id = Gio.bus_own_name_on_connection(
                self._bus,
                bus_name,
                Gio.BusNameOwnerFlags.NONE,
                None,
                None,
            )
            # Register with StatusNotifierWatcher if running (GNOME AppIndicator / KDE)
            self._bus.call_sync(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            self._active = True
            self._timer_id = GLib.timeout_add_seconds(3, self._refresh_tick)
            return True
        except Exception:
            # Watcher absent (e.g. AppIndicator GNOME extension not enabled) — fail softly
            self.stop()
            return False

    def stop(self) -> None:
        try:
            from gi.repository import Gio, GLib
        except Exception:
            return
        if self._timer_id:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = 0
        if self._bus is not None:
            if self._sni_reg_id:
                try:
                    self._bus.unregister_object(self._sni_reg_id)
                except Exception:
                    pass
                self._sni_reg_id = 0
            if self._menu_reg_id:
                try:
                    self._bus.unregister_object(self._menu_reg_id)
                except Exception:
                    pass
                self._menu_reg_id = 0
        if self._bus_name_id:
            try:
                Gio.bus_unown_name(self._bus_name_id)
            except Exception:
                pass
            self._bus_name_id = 0
        self._active = False

    def _refresh_tick(self) -> bool:
        try:
            from gi.repository import GLib

            info = self._get_summary() or {}
            cpu_t = info.get("cpu_temp_c")
            gpu_txt = info.get("gpu_label", "D3COLD")
            cpu_str = f"{cpu_t:.0f}°C" if cpu_t is not None else "--°C"
            new_line = f"HELION · CPU {cpu_str} · GPU {gpu_txt}"
            if new_line != self._status_line:
                self._status_line = new_line
                self._revision += 1
                if self._bus is not None:
                    self._bus.emit_signal(
                        None,
                        "/StatusNotifierItem",
                        "org.kde.StatusNotifierItem",
                        "NewToolTip",
                        None,
                    )
                    self._bus.emit_signal(
                        None,
                        "/MenuBar",
                        "com.canonical.dbusmenu",
                        "LayoutUpdated",
                        GLib.Variant("(ui)", (self._revision, 0)),
                    )
        except Exception:
            pass
        return True

    def _on_sni_get_prop(self, _conn: Any, _sender: str, _path: str, _iface: str, prop: str) -> Any:
        from gi.repository import GLib

        if prop == "Category":
            return GLib.Variant("s", "Hardware")
        if prop == "Id":
            return GLib.Variant("s", "helion-command-suite")
        if prop == "Title":
            return GLib.Variant("s", "HELION Command Suite")
        if prop == "Status":
            return GLib.Variant("s", "Active")
        if prop == "IconName":
            return GLib.Variant("s", self._icon_name)
        if prop == "IconThemePath":
            return GLib.Variant("s", self._icon_theme_path)
        if prop == "Menu":
            return GLib.Variant("o", "/MenuBar")
        if prop == "ItemIsMenu":
            return GLib.Variant("b", False)
        if prop == "ToolTip":
            return GLib.Variant(
                "(sa(iiay)ss)",
                (self._icon_name, [], "HELION // PHN16-73", self._status_line),
            )
        return None

    def _on_sni_method(
        self, _conn: Any, _sender: str, _path: str, _iface: str, method: str, _params: Any, inv: Any
    ) -> None:
        if method in ("Activate", "SecondaryActivate"):
            try:
                self._on_toggle_window()
            except Exception:
                pass
        inv.return_value(None)

    def _on_menu_get_prop(self, _conn: Any, _sender: str, _path: str, _iface: str, prop: str) -> Any:
        from gi.repository import GLib

        if prop == "Version":
            return GLib.Variant("u", 3)
        if prop == "Status":
            return GLib.Variant("s", "normal")
        return None

    def _build_menu_item(self, item_id: int, props: Dict[str, Any], children: Optional[list] = None) -> Any:
        from gi.repository import GLib

        vprops: Dict[str, Any] = {}
        for k, v in props.items():
            if isinstance(v, bool):
                vprops[k] = GLib.Variant("b", v)
            elif isinstance(v, int):
                vprops[k] = GLib.Variant("i", v)
            else:
                vprops[k] = GLib.Variant("s", str(v))
        child_variants = [GLib.Variant("(ia{sv}av)", c) for c in (children or [])]
        return (item_id, vprops, child_variants)

    def _build_root_layout(self) -> Any:
        profile_children = [
            self._build_menu_item(11, {"label": "Stealth (Quiet)"}),
            self._build_menu_item(12, {"label": "Balanced"}),
            self._build_menu_item(13, {"label": "Performance"}),
            self._build_menu_item(14, {"label": "Turbo Overdrive"}),
        ]
        items = [
            self._build_menu_item(1, {"label": self._status_line, "enabled": False}),
            self._build_menu_item(2, {"type": "separator"}),
            self._build_menu_item(3, {"label": "Show / Hide HELION Cockpit"}),
            self._build_menu_item(10, {"label": "Thermal Profile", "children-display": "submenu"}, profile_children),
            self._build_menu_item(20, {"label": "Toggle Game Boost"}),
            self._build_menu_item(21, {"label": "Toggle 80% Battery Guard"}),
            self._build_menu_item(90, {"type": "separator"}),
            self._build_menu_item(99, {"label": "Quit HELION"}),
        ]
        return self._build_menu_item(0, {"children-display": "submenu"}, items)

    def _on_menu_method(
        self, _conn: Any, _sender: str, _path: str, _iface: str, method: str, params: Any, inv: Any
    ) -> None:
        from gi.repository import GLib

        if method == "GetLayout":
            layout = self._build_root_layout()
            inv.return_value(GLib.Variant("(u(ia{sv}av))", (self._revision, layout)))
            return
        if method == "AboutToShow":
            self._refresh_tick()
            inv.return_value(GLib.Variant("(b)", (True,)))
            return
        if method == "GetGroupProperties":
            inv.return_value(GLib.Variant("(a(ia{sv}))", ([],)))
            return
        if method == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                if item_id == 3:
                    self._on_toggle_window()
                elif item_id == 11:
                    self._on_profile("quiet")
                elif item_id == 12:
                    self._on_profile("balanced")
                elif item_id == 13:
                    self._on_profile("performance")
                elif item_id == 14:
                    self._on_profile("turbo")
                elif item_id == 20:
                    self._on_toggle_game_boost()
                elif item_id == 21:
                    self._on_toggle_battery_guard()
                elif item_id == 99:
                    self._on_quit()
            inv.return_value(None)
            return
        inv.return_value(None)
