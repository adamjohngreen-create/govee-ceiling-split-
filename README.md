# Govee Ceiling Split

Makes the ring and the main light of a Govee H60A1 two separate lights in Home Assistant.

- **Main light:** set over your local network, with its real white LEDs, 2200 K to 6500 K.
- **Ring:** set through Govee's official cloud API, because this model ignores ring commands sent locally. It needs internet and a free Govee API key, and Govee allows about 10 commands a minute per light.

## Install

1. Turn on LAN Control for the light in the Govee Home app, and add the built-in **Govee lights local** integration.
2. In the Govee Home app, open your profile's settings and choose **Apply for API Key**. Govee emails it to you.
3. Install this repository from the Marketplace (Add from link) and restart Home Assistant.
4. Settings, Devices & services, Add integration, **Govee Ceiling Split**. The key is asked for once and reused for further lights.

The key is stored in Home Assistant's own configuration storage and is only sent to `openapi.api.govee.com`.

## Good to know

- **White or the ring, not both.** The light switches its ring off in white, and leaves white as soon as the ring is used. So turning on the ring turns off a white main light, and the other way round.
- The main light can show a colour together with the ring, but its colour LEDs are dim.
- Use `transition` to fade: on, off, dimming, and between white and the ring. The Configure screen of each light fine-tunes it.
- White on the ring is mixed from colours.
- Home Assistant shows what it last sent. On/off changes made elsewhere are followed; colours changed in the Govee app are not.

Not affiliated with Govee. Local protocol facts come from [Galorhallen/govee-local-api](https://github.com/Galorhallen/govee-local-api).
