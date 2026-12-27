"""One native HA notification per entry, without provider text or credentials."""

from homeassistant.components import persistent_notification


def update_cloud_notification(hass, entry, reason):
    """Keep a single actionable notification until Cloud readings recover."""
    notification_id = f"sigen_hybrid_cloud_{entry.entry_id}"
    if reason is None:
        persistent_notification.async_dismiss(hass, notification_id)
        return
    if reason == "authentication_required":
        message = (
            "Sigenergy Cloud sign-in needs your attention. Open **Settings → Devices & services** "
            "and select **Reconfigure** on the Sigenergy TC sign-in alert. If Sigenergy asks for email "
            "verification, enter the code in Home Assistant. Automatic Cloud sign-in attempts are paused. "
            "Configured local Modbus monitoring continues."
        )
    else:
        message = (
            "Sigenergy TC cannot reach Sigenergy Cloud. This may be a provider or network outage; "
            "it does not confirm an incorrect password. TC will retry with its request cooldown. "
            "If sign-in requires attention, Home Assistant will ask you to reauthenticate. "
            "Configured local Modbus monitoring continues."
        )
    persistent_notification.async_create(hass, message, title="Sigenergy TC: Cloud connection", notification_id=notification_id)
