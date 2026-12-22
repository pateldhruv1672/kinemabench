#include "protocol.hpp"

namespace kinema {
namespace {

std::uint16_t u16(const std::uint8_t* p) { return static_cast<std::uint16_t>(p[0] | (p[1] << 8)); }
std::int16_t i16(const std::uint8_t* p) { return static_cast<std::int16_t>(u16(p)); }
std::uint32_t u32(const std::uint8_t* p) {
  return static_cast<std::uint32_t>(u16(p)) | (static_cast<std::uint32_t>(u16(p + 2)) << 16U);
}

void read_axis(Sample& out, std::size_t axis, const std::uint8_t* p) {
  out.position_um[axis] = static_cast<std::int32_t>(u32(p));
  out.velocity[axis] = i16(p + 4);
  out.current_ma[axis] = i16(p + 6);
}

}  // namespace

std::uint16_t crc16(const std::uint8_t* data, std::size_t size) {
  std::uint32_t crc = 0xFFFFU;
  for (std::size_t i = 0; i < size; ++i) {
    crc ^= static_cast<std::uint32_t>(data[i]) << 8U;
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x8000U) != 0 ? (crc << 1U) ^ 0x1021U : crc << 1U;
    }
    crc &= 0xFFFFU;
  }
  return static_cast<std::uint16_t>(crc);
}

std::optional<Sample> SerialDecoder::feed(std::uint8_t byte) {
  if (byte != 0) {
    if (size_ == buffer_.size()) {
      overflow_ = true;
    } else {
      buffer_[size_++] = byte;
    }
    return std::nullopt;
  }
  std::optional<Sample> out;
  if (size_ > 0) {
    if (!overflow_) {
      out = decode();
    }
    if (!out) {
      ++errors_;
    }
  }
  size_ = 0;
  overflow_ = false;
  return out;
}

std::optional<Sample> SerialDecoder::decode() {
  std::array<std::uint8_t, kPacket> packet{};
  std::size_t read = 0;
  std::size_t written = 0;
  while (read < size_) {
    const std::size_t copy = static_cast<std::size_t>(buffer_[read++]) - 1;
    if (copy > size_ - read || copy > packet.size() - written) {
      return std::nullopt;
    }
    for (std::size_t i = 0; i < copy; ++i) {
      packet[written++] = buffer_[read++];
    }
    if (read < size_) {
      if (written == packet.size()) {
        return std::nullopt;
      }
      packet[written++] = 0;
    }
  }
  constexpr std::size_t kBody = kPacket - 2;
  if (written != kPacket || packet[0] != 0x01 ||
      crc16(packet.data(), kBody) != u16(&packet[kBody])) {
    return std::nullopt;
  }
  Sample out{};
  out.seq = u16(&packet[1]);
  out.device_us = u32(&packet[3]);
  out.status = u16(&packet[7]);
  for (std::size_t axis = 0; axis < kAxes; ++axis) {
    read_axis(out, axis, &packet[9 + axis * 8]);
  }
  for (std::size_t i = 0; i < kSensors; ++i) {
    out.adc[i] = i16(&packet[25 + i * 2]);
  }
  return out;
}

std::optional<Sample> CanAssembler::feed(const CanFrame& frame) {
  constexpr std::array<std::uint32_t, 4> kIds = {0x100, 0x110, 0x111, 0x120};
  int part = 0;
  while (part < 4 && kIds[static_cast<std::size_t>(part)] != frame.id) {
    ++part;
  }
  if (part == 4) {
    return std::nullopt;  // other traffic on the bus
  }
  if (frame.len != 8 || part != next_part_) {
    if (frame.len != 8 || next_part_ != 0) {
      ++errors_;
    }
    next_part_ = 0;
    if (frame.len != 8 || part != 0) {
      return std::nullopt;
    }
  }
  switch (part) {
    case 0:
      pending_ = {};
      pending_.seq = u16(frame.data);
      pending_.device_us = u32(frame.data + 2);
      pending_.status = u16(frame.data + 6);
      break;
    case 1:
    case 2:
      read_axis(pending_, static_cast<std::size_t>(part - 1), frame.data);
      break;
    default:
      for (std::size_t i = 0; i < kSensors; ++i) {
        pending_.adc[i] = i16(frame.data + i * 2);
      }
      next_part_ = 0;
      return pending_;
  }
  next_part_ = part + 1;
  return std::nullopt;
}

}  // namespace kinema
