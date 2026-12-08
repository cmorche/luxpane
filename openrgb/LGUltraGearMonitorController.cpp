/*---------------------------------------------------------*\
| LGUltraGearMonitorController.cpp                          |
| OpenRGB Controller for LG UltraGear Rear RGB Lighting     |
| Supported USB IDs:                                        |
|   0x043E:0x9A8A (Usage Page 0xFF01 - 27GS95QE, 27GN950)   |
|   0x043E:0x9A57 (38GL950G)                                |
\*---------------------------------------------------------*/

#include <cstring>
#include <cstdint>
#include <cwchar>
#include <mutex>
#include <string>
#include <hidapi.h>

#include "Detector.h"
#include "RGBController.h"
#include "StringUtils.h"

#define LG_VID                  0x043E
#define LG_ULTRAWIDE_PID        0x9A57
#define LG_MONITOR_CONTROLS_PID 0x9A8A
#define LG_LIGHTING_UPAGE       0xFF01
#define LG_LIGHTING_USAGE       0x0001

/*---------------------------------------------------------*\
| Compute 8-bit CRC (polynomial 0x101) over LG 'SC' header  |
| and command body prior to the 'ED' (0x45 0x44) footer.    |
\*---------------------------------------------------------*/
static uint8_t lg_calc_crc(const uint8_t* data, size_t len)
{
    uint8_t crc = 0;
    for(size_t i = 0; i < len; i++)
    {
        crc ^= data[i];
        for(int b = 0; b < 8; b++)
        {
            uint16_t tmp = static_cast<uint16_t>(crc) << 1;
            if(tmp & 0x100)
            {
                tmp ^= 0x101;
            }
            crc = static_cast<uint8_t>(tmp);
        }
    }
    return crc;
}

class LGUltraGearController
{
public:
    LGUltraGearController(hid_device* dev_handle, const char* path)
        : dev(dev_handle), location(path)
    {
        wchar_t serial_wchar[128] = {0};
        if(hid_get_serial_number_string(dev, serial_wchar, 127) == 0)
        {
            serial = StringUtils::wstring_to_string(serial_wchar);
        }
    }

    ~LGUltraGearController()
    {
        std::lock_guard<std::mutex> lock(io_mutex);
        if(dev)
        {
            hid_close(dev);
            dev = nullptr;
        }
    }

    std::string GetLocation() const { return "HID: " + location; }
    std::string GetSerial() const   { return serial; }

    void SetPower(bool on)
    {
        uint8_t payload[7] = {
            0x53, 0x43, 0xCF, 0x02, 0x02,
            static_cast<uint8_t>(on ? 0x01 : 0x02),
            0x00
        };
        SendFrame(payload, sizeof(payload));
        if(!on)
        {
            has_cached_rgb = false;
        }
    }

    void SelectSlot(uint8_t slot)
    {
        if(slot < 1 || slot > 4) slot = 1;
        uint8_t payload[7] = { 0x53, 0x43, 0xCA, 0x02, 0x02, 0x03, slot };
        SendFrame(payload, sizeof(payload));
        has_cached_rgb = false;
    }

    void SetColor(uint8_t slot, uint8_t r, uint8_t g, uint8_t b)
    {
        if(slot < 1 || slot > 4) slot = 1;
        if(has_cached_rgb && slot == cached_slot && r == cached_r && g == cached_g && b == cached_b)
        {
            return;
        }
        uint8_t payload[9] = { 0x53, 0x43, 0xCD, 0x02, 0x04, slot, r, g, b };
        SendFrame(payload, sizeof(payload));
        has_cached_rgb = true;
        cached_slot    = slot;
        cached_r       = r;
        cached_g       = g;
        cached_b       = b;
    }

private:
    void SendFrame(const uint8_t* payload, size_t len)
    {
        std::lock_guard<std::mutex> lock(io_mutex);
        if(!dev || len > 61) return;

        uint8_t buf[65];
        std::memset(buf, 0x00, sizeof(buf));
        buf[0] = 0x00; // Leading 0x00 Report ID for unnumbered 64-byte HID reports
        std::memcpy(buf + 1, payload, len);
        buf[1 + len] = lg_calc_crc(payload, len);
        buf[2 + len] = 0x45; // 'E'
        buf[3 + len] = 0x44; // 'D'
        hid_write(dev, buf, sizeof(buf));
    }

    hid_device* dev;
    std::string location;
    std::string serial;
    std::mutex  io_mutex;
    bool        has_cached_rgb = false;
    uint8_t     cached_slot    = 0;
    uint8_t     cached_r       = 0;
    uint8_t     cached_g       = 0;
    uint8_t     cached_b       = 0;
};

enum
{
    LG_MODE_DIRECT = 0,
    LG_MODE_SLOT_1 = 1,
    LG_MODE_SLOT_2 = 2,
    LG_MODE_SLOT_3 = 3,
    LG_MODE_SLOT_4 = 4,
    LG_MODE_OFF    = 5
};

class RGBController_LGUltraGear : public RGBController
{
public:
    explicit RGBController_LGUltraGear(LGUltraGearController* controller_ptr)
        : controller(controller_ptr)
    {
        name        = "LG UltraGear Monitor";
        vendor      = "LG Electronics";
        type        = DEVICE_TYPE_LEDSTRIP;
        description = "LG UltraGear Hexagon / Sphere Rear RGB Lighting";
        location    = controller->GetLocation();
        serial      = controller->GetSerial();

        mode Direct;
        Direct.name       = "Direct";
        Direct.value      = LG_MODE_DIRECT;
        Direct.flags      = MODE_FLAG_HAS_PER_LED_COLOR;
        Direct.color_mode = MODE_COLORS_PER_LED;
        modes.push_back(Direct);

        for(uint8_t s = 1; s <= 4; s++)
        {
            mode SlotMode;
            SlotMode.name       = "Static Slot " + std::to_string(s);
            SlotMode.value      = s;
            SlotMode.flags      = MODE_FLAG_HAS_PER_LED_COLOR;
            SlotMode.color_mode = MODE_COLORS_PER_LED;
            modes.push_back(SlotMode);
        }

        mode Off;
        Off.name          = "Off";
        Off.value         = LG_MODE_OFF;
        Off.flags         = 0;
        Off.color_mode    = MODE_COLORS_NONE;
        modes.push_back(Off);

        SetupZones();
    }

    ~RGBController_LGUltraGear()
    {
        delete controller;
    }

    void SetupZones() override
    {
        zone hex_zone;
        hex_zone.name       = "Rear Hexagon Lighting";
        hex_zone.type       = ZONE_TYPE_SINGLE;
        hex_zone.leds_min   = 1;
        hex_zone.leds_max   = 1;
        hex_zone.leds_count = 1;
        hex_zone.matrix_map = nullptr;
        zones.push_back(hex_zone);

        led hex_led;
        hex_led.name = "Rear Hexagon LED";
        leds.push_back(hex_led);

        SetupColors();
    }

    void ResizeZone(int, int) override {}
    void SetCustomMode() override { active_mode = 0; }

    void DeviceUpdateMode() override
    {
        int val = modes[active_mode].value;
        if(val == LG_MODE_OFF)
        {
            controller->SetPower(false);
        }
        else
        {
            uint8_t slot = (val >= LG_MODE_SLOT_1 && val <= LG_MODE_SLOT_4) ? static_cast<uint8_t>(val) : 1;
            controller->SetPower(true);
            controller->SelectSlot(slot);
            DeviceUpdateLEDs();
        }
    }

    void DeviceUpdateLEDs() override
    {
        int val = modes[active_mode].value;
        if(val == LG_MODE_OFF || colors.empty()) return;
        uint8_t slot = (val >= LG_MODE_SLOT_1 && val <= LG_MODE_SLOT_4) ? static_cast<uint8_t>(val) : 1;
        RGBColor c = colors[0];
        controller->SetColor(slot, RGBGetRValue(c), RGBGetGValue(c), RGBGetBValue(c));
    }

    void UpdateZoneLEDs(int) override   { DeviceUpdateLEDs(); }
    void UpdateSingleLED(int) override  { DeviceUpdateLEDs(); }

private:
    LGUltraGearController* controller;
};

void DetectLGUltraGearControllers(hid_device_info* info, const std::string&)
{
    hid_device* dev = hid_open_path(info->path);
    if(dev)
    {
        LGUltraGearController*     controller     = new LGUltraGearController(dev, info->path);
        RGBController_LGUltraGear* rgb_controller = new RGBController_LGUltraGear(controller);
        ResourceManager::get()->RegisterRGBController(rgb_controller);
    }
}

REGISTER_HID_DETECTOR_PU("LG UltraGear Monitor", DetectLGUltraGearControllers, LG_VID, LG_MONITOR_CONTROLS_PID, LG_LIGHTING_UPAGE, LG_LIGHTING_USAGE);
REGISTER_HID_DETECTOR("LG UltraGear 38GL950G", DetectLGUltraGearControllers, LG_VID, LG_ULTRAWIDE_PID);
