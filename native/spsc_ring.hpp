#pragma once

#include <atomic>
#include <cstddef>
#include <new>
#include <stdexcept>
#include <type_traits>
#include <vector>

namespace kinema {

/// Lock-free ring for exactly one producer thread and one consumer thread.
/// When full, push() fails instead of overwriting, so loss is always counted.
template <typename T>
class SpscRing {
  static_assert(std::is_trivially_copyable_v<T>);
  static_assert(std::atomic<std::size_t>::is_always_lock_free);

 public:
  explicit SpscRing(std::size_t capacity) : slots_(capacity), mask_(capacity - 1) {
    if (capacity < 2 || (capacity & mask_) != 0) {
      throw std::invalid_argument("ring capacity must be a power of two");
    }
  }

  /// Producer only.
  bool push(const T& value) {
    const std::size_t head = head_.load(std::memory_order_relaxed);
    if (head - cached_tail_ == slots_.size()) {
      cached_tail_ = tail_.load(std::memory_order_acquire);
      if (head - cached_tail_ == slots_.size()) {
        return false;
      }
    }
    slots_[head & mask_] = value;
    head_.store(head + 1, std::memory_order_release);
    return true;
  }

  /// Consumer only.
  std::size_t pop(T* out, std::size_t max) {
    const std::size_t tail = tail_.load(std::memory_order_relaxed);
    const std::size_t ready = head_.load(std::memory_order_acquire) - tail;
    const std::size_t n = ready < max ? ready : max;
    for (std::size_t i = 0; i < n; ++i) {
      out[i] = slots_[(tail + i) & mask_];
    }
    tail_.store(tail + n, std::memory_order_release);
    return n;
  }

  std::size_t size() const {
    // Read tail first: head can only grow meanwhile, so this never underflows.
    const std::size_t tail = tail_.load(std::memory_order_acquire);
    return head_.load(std::memory_order_acquire) - tail;
  }

 private:
  static constexpr std::size_t kLine = 128;  // covers Apple silicon and x86 prefetch pairs

  std::vector<T> slots_;
  std::size_t mask_;
  alignas(kLine) std::atomic<std::size_t> head_{0};
  std::size_t cached_tail_ = 0;  // producer's last view of tail_
  alignas(kLine) std::atomic<std::size_t> tail_{0};
};

}  // namespace kinema
