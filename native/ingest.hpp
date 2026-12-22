#pragma once

#include <atomic>
#include <cstdint>
#include <string>
#include <thread>

#include "protocol.hpp"
#include "spsc_ring.hpp"

namespace kinema {

enum class Framing { kSerial, kCan };

struct IngestStats {
  std::uint64_t samples;        // decoded and queued
  std::uint64_t overflow;       // decoded but lost because the ring was full
  std::uint64_t sequence_lost;  // skipped by the device's own counter
  std::uint64_t bad_packets;
  std::uint64_t queued;
};

/// Reads telemetry from a file descriptor on its own thread and hands samples
/// over through a lock-free ring. The descriptor is duplicated, so the caller
/// may close its copy at any time.
class IngestWorker {
 public:
  IngestWorker(int fd, Framing framing, std::size_t capacity);
  ~IngestWorker();
  IngestWorker(const IngestWorker&) = delete;
  IngestWorker& operator=(const IngestWorker&) = delete;

  void stop();
  /// Consumer side: call from one thread only.
  std::size_t drain(Sample* out, std::size_t max) { return ring_.pop(out, max); }
  std::size_t queued() const { return ring_.size(); }
  IngestStats stats() const;
  /// False once the link reported an error or end of file.
  bool link_up() const { return link_up_.load(std::memory_order_acquire); }

 private:
  void run();
  void accept(Sample sample);

  int fd_ = -1;
  int wake_[2] = {-1, -1};
  Framing framing_;
  SpscRing<Sample> ring_;
  SerialDecoder serial_;
  CanAssembler can_;
  bool first_ = true;
  std::uint32_t last_seq_ = 0;
  std::uint32_t last_us_ = 0;
  std::int64_t device_us_ = 0;
  std::atomic<std::uint64_t> samples_{0};
  std::atomic<std::uint64_t> overflow_{0};
  std::atomic<std::uint64_t> lost_{0};
  std::atomic<std::uint64_t> bad_{0};
  std::atomic<bool> link_up_{true};
  std::thread thread_;
};

}  // namespace kinema
