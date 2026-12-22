#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>

namespace kinema {

inline constexpr std::size_t kAxes = 2;
inline constexpr std::size_t kSensors = 4;

/// One telemetry tick, in raw device units.
struct Sample {
  std::int64_t host_ns;    // system clock when the bytes were read
  std::int64_t device_us;  // device clock, with 32-bit wraps removed
  std::uint32_t seq;
  std::uint32_t status;
  std::int32_t position_um[kAxes];
  std::int16_t velocity[kAxes];  // 0.1 mm/s
  std::int16_t current_ma[kAxes];
  std::int16_t adc[kSensors];
};

std::uint16_t crc16(const std::uint8_t* data, std::size_t size);

/// Byte stream to samples. Packets are COBS encoded and zero delimited:
/// type 0x01 | seq u16 | t_us u32 | status u16 | 2 x (pos i32, vel i16, cur i16)
/// | 4 x adc i16 | crc16, all little endian.
class SerialDecoder {
 public:
  std::optional<Sample> feed(std::uint8_t byte);
  std::uint64_t errors() const { return errors_; }

 private:
  static constexpr std::size_t kPacket = 35;
  static constexpr std::size_t kMaxEncoded = kPacket + 1;
  std::optional<Sample> decode();

  std::array<std::uint8_t, kMaxEncoded> buffer_{};
  std::size_t size_ = 0;
  bool overflow_ = false;
  std::uint64_t errors_ = 0;
};

/// Same memory layout as Linux `struct can_frame`.
struct CanFrame {
  std::uint32_t id;
  std::uint8_t len;
  std::uint8_t pad[3];
  std::uint8_t data[8];
};
static_assert(sizeof(CanFrame) == 16);

/// CAN frames to samples. A tick is four frames in order: 0x100 (seq u16,
/// t_us u32, status u16), 0x110 and 0x111 (pos i32, vel i16, cur i16) and
/// 0x120 (4 x adc i16). A tick with any part missing is discarded and counted.
class CanAssembler {
 public:
  std::optional<Sample> feed(const CanFrame& frame);
  std::uint64_t errors() const { return errors_; }

 private:
  Sample pending_{};
  int next_part_ = 0;
  std::uint64_t errors_ = 0;
};

}  // namespace kinema
