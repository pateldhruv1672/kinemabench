#include "ingest.hpp"

#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <system_error>

namespace kinema {

IngestWorker::IngestWorker(int fd, Framing framing, std::size_t capacity)
    : framing_(framing), ring_(capacity) {
  fd_ = ::fcntl(fd, F_DUPFD_CLOEXEC, 0);
  if (fd_ < 0) {
    throw std::system_error(errno, std::generic_category(), "telemetry descriptor");
  }
  if (::pipe(wake_) != 0) {
    const int error = errno;
    ::close(fd_);
    throw std::system_error(error, std::generic_category(), "wake pipe");
  }
  ::fcntl(fd_, F_SETFL, ::fcntl(fd_, F_GETFL) | O_NONBLOCK);
  try {
    thread_ = std::thread(&IngestWorker::run, this);
  } catch (...) {
    ::close(fd_);
    ::close(wake_[0]);
    ::close(wake_[1]);
    throw;
  }
}

IngestWorker::~IngestWorker() {
  stop();
  ::close(fd_);
  ::close(wake_[0]);
  ::close(wake_[1]);
}

void IngestWorker::stop() {
  if (thread_.joinable()) {
    const char byte = 1;
    while (::write(wake_[1], &byte, 1) < 0 && errno == EINTR) {
    }
    thread_.join();
  }
}

IngestStats IngestWorker::stats() const {
  return {samples_.load(std::memory_order_relaxed), overflow_.load(std::memory_order_relaxed),
          lost_.load(std::memory_order_relaxed), bad_.load(std::memory_order_relaxed),
          ring_.size()};
}

void IngestWorker::accept(Sample sample) {
  sample.host_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
                       std::chrono::system_clock::now().time_since_epoch())
                       .count();
  const auto raw_us = static_cast<std::uint32_t>(sample.device_us);
  if (first_) {
    first_ = false;
    device_us_ = raw_us;
  } else {
    // Unsigned subtraction removes the 71-minute wrap of the device clock.
    device_us_ += static_cast<std::uint32_t>(raw_us - last_us_);
    const std::uint32_t step = (sample.seq - last_seq_) & 0xFFFFU;
    if (step > 1) {
      lost_.fetch_add(step - 1, std::memory_order_relaxed);
    }
  }
  last_us_ = raw_us;
  last_seq_ = sample.seq;
  sample.device_us = device_us_;
  (ring_.push(sample) ? samples_ : overflow_).fetch_add(1, std::memory_order_relaxed);
}

void IngestWorker::run() {
  std::array<std::uint8_t, 4096> buffer{};
  std::array<pollfd, 2> fds = {{{fd_, POLLIN, 0}, {wake_[0], POLLIN, 0}}};
  while (true) {
    if (::poll(fds.data(), fds.size(), -1) < 0) {
      if (errno == EINTR) {
        continue;
      }
      break;
    }
    if (fds[1].revents != 0) {
      return;
    }
    if (fds[0].revents == 0) {
      continue;
    }
    const std::size_t want = framing_ == Framing::kCan ? sizeof(CanFrame) : buffer.size();
    const ssize_t got = ::read(fd_, buffer.data(), want);
    if (got < 0 && (errno == EAGAIN || errno == EINTR)) {
      if ((fds[0].revents & (POLLHUP | POLLERR | POLLNVAL)) != 0) {
        break;
      }
      continue;
    }
    if (got <= 0) {
      break;
    }
    if (framing_ == Framing::kCan) {
      // SocketCAN and datagram sockets return exactly one frame per read.
      CanFrame frame{};
      if (got == static_cast<ssize_t>(sizeof frame)) {
        std::memcpy(&frame, buffer.data(), sizeof frame);
        if (const auto sample = can_.feed(frame)) {
          accept(*sample);
        }
      }
      bad_.store(can_.errors(), std::memory_order_relaxed);
      continue;
    }
    for (ssize_t i = 0; i < got; ++i) {
      if (const auto sample = serial_.feed(buffer[static_cast<std::size_t>(i)])) {
        accept(*sample);
      }
    }
    bad_.store(serial_.errors(), std::memory_order_relaxed);
  }
  link_up_.store(false, std::memory_order_release);
}

}  // namespace kinema
