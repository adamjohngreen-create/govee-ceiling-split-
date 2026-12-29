# Govee Ceiling Split

Makes the ring and the main light of a Govee H60A1 two separate lights in Home Assistant.

- Local only: no cloud, no Govee account or API key.
- The main light uses its real white LEDs, 2700 K to 6500 K. White on the ring is mixed from colours.
- Runs next to the built-in Govee integration and never opens the reply port that one uses.

## Install

1. Turn on LAN Control for the light in the Govee Home app.
2. Copy `custom_components/govee_ceiling_split` into the `custom_components` folder in your Home Assistant config folder.
3. Restart Home Assistant.
4. Settings, Devices & services, Add integration, **Govee Ceiling Split**. Add each light once.

## If something looks wrong

- **The wrong part lights up:** run the action `govee_ceiling_split.test_zone` with zone 14, then others, until only the main light turns red. Put that number in the light's Configure screen.
- **Dimming the main light also dims the ring:** change the dimming choice on the same screen.

Home Assistant shows what it last sent, since the light does not report its zones. On/off changes made elsewhere are followed when the built-in integration also has the light, about 20 seconds late at most after a command from here. Colours changed in the Govee app are not seen. Using the built-in entity or a scene repaints both parts.

## Credits

Protocol facts come from [teh-hippo/ha-govee-led-ble](https://github.com/teh-hippo/ha-govee-led-ble) (MIT), [Galorhallen/govee-local-api](https://github.com/Galorhallen/govee-local-api) (Apache 2.0) and [raulpetruta/ha-govee-ring](https://github.com/raulpetruta/ha-govee-ring) (MIT). Not affiliated with Govee.
