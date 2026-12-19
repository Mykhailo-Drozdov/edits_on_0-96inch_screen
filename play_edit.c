#include <stdint.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/i2c_master.h"
#include "esp_log.h"

/* ======================================================================
 * Этот файл проигрывает кадры, сгенерированные convert_edit.py.
 *
 * 1) Запусти convert_edit.py на своём компе -> получишь файл edit_frames.h
 * 2) Положи edit_frames.h в папку src/ своего ESP-IDF проекта рядом
 *    с этим файлом.
 * 3) Больше ничего менять не нужно — всё (fps, кол-во кадров, размер)
 *    конвертер уже прописал в edit_frames.h автоматически.
 * ====================================================================== */
#include "edit_frames.h"   // сюда конвертер кладёт edit_data[][], EDIT_FPS и т.д.

/* ================== НАСТРОЙКИ ЖЕЛЕЗА (как раньше) ================== */
#define SDA_PIN      GPIO_NUM_21
#define SCL_PIN      GPIO_NUM_22
#define OLED_ADDR    0x3C
#define I2C_SPEED_HZ 400000

#define W 128
#define H 64

static const char *TAG = "OLED_EDIT";
static i2c_master_dev_handle_t dev;

static esp_err_t oled_cmds(const uint8_t *c, size_t n)
{
    uint8_t buf[32];
    buf[0] = 0x00;
    memcpy(&buf[1], c, n);
    return i2c_master_transmit(dev, buf, n + 1, 1000);
}

static void oled_init(void)
{
    const uint8_t init[] = {
        0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40,
        0x8D, 0x14, 0x20, 0x02, 0xA1, 0xC8, 0xDA, 0x12,
        0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0xAF,
    };
    ESP_ERROR_CHECK(oled_cmds(init, sizeof(init)));
}

// Выводит один готовый кадр (уже в формате страниц SSD1306, 1024 байта) на экран
static void oled_show_frame(const uint8_t *frame)
{
    static uint8_t tx[W + 1];
    tx[0] = 0x40;
    for (uint8_t page = 0; page < H / 8; page++) {
        const uint8_t pos[] = {(uint8_t)(0xB0 | page), 0x00, 0x10};
        oled_cmds(pos, sizeof(pos));
        memcpy(&tx[1], &frame[page * W], W);
        i2c_master_transmit(dev, tx, sizeof(tx), 1000);
    }
}

/* ---------- проигрывание всего ролика один раз ---------- */
static void play_edit_once(void)
{
    const uint32_t frame_delay_ms = 1000 / EDIT_FPS;   // интервал между кадрами
    for (uint32_t i = 0; i < EDIT_FRAME_COUNT; i++) {
        TickType_t t0 = xTaskGetTickCount();
        oled_show_frame(edit_data[i]);
        // ждём остаток времени кадра, чтобы скорость была стабильной,
        // даже если сам вывод кадра занял какое-то время
        TickType_t elapsed = xTaskGetTickCount() - t0;
        TickType_t want = pdMS_TO_TICKS(frame_delay_ms);
        if (elapsed < want) vTaskDelay(want - elapsed);
    }
}

/* ===================== main ===================== */
void app_main(void)
{
    i2c_master_bus_config_t bus_cfg = {
        .i2c_port = I2C_NUM_0,
        .sda_io_num = SDA_PIN,
        .scl_io_num = SCL_PIN,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };
    i2c_master_bus_handle_t bus;
    ESP_ERROR_CHECK(i2c_new_master_bus(&bus_cfg, &bus));

    if (i2c_master_probe(bus, OLED_ADDR, 1000) != ESP_OK) {
        ESP_LOGE(TAG, "Дисплей не найден по адресу 0x%02X", OLED_ADDR);
    }

    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = OLED_ADDR,
        .scl_speed_hz = I2C_SPEED_HZ,
    };
    ESP_ERROR_CHECK(i2c_master_bus_add_device(bus, &dev_cfg, &dev));

    oled_init();
    ESP_LOGI(TAG, "Проигрываю edit: %d кадров, %d fps", EDIT_FRAME_COUNT, EDIT_FPS);

    while (1) {
        play_edit_once();
        vTaskDelay(pdMS_TO_TICKS(1000));   // пауза перед повтором
    }
}
