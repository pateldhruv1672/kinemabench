#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>

#include "ingest.hpp"

namespace {

#define CHECK(condition)                                           \
  do {                                                             \
    if (!(condition)) {                                            \
      std::fprintf(stderr, "line %d: %s\n", __LINE__, #condition); \
      std::exit(1);                                                \
    }                                                              \
  } while (false)

void ring_keeps_order_across_threads() {
  struct Item {
    std::uint64_t a;
    std::uint64_t b;
  };
  constexpr std::uint64_t kItems = 2'000'000;
  kinema::SpscRing<Item> ring(1024);
  std::thread producer([&] {
    for (std::uint64_t i = 0; i < kItems; ++i) {
      while (!ring.push({i, ~i})) {
        std::this_thread::yield();
      }
    }
  });
  std::vector<Item> batch(300);
  std::uint64_t next = 0;
  while (next < kItems) {
    const std::size_t n = ring.pop(batch.data(), batch.size());
    for (std::size_t i = 0; i < n; ++i, ++next) {
      CHECK(batch[i].a == next && batch[i].b == ~next);  // ordered and not torn
    }
    if (n == 0) {
      std::this_thread::yield();
    }
  }
  producer.join();
  CHECK(ring.size() == 0);
}

void ring_refuses_when_full() {
  kinema::SpscRing<int> ring(4);
  for (int i = 0; i < 4; ++i) {
    CHECK(ring.push(i));
  }
  CHECK(!ring.push(4));
  int out[8];
  CHECK(ring.pop(out, 8) == 4 && out[0] == 0 && out[3] == 3);
  CHECK(ring.push(5));
  bool threw = false;
  try {
    kinema::SpscRing<int> bad(6);
  } catch (const std::invalid_argument&) {
    threw = true;
  }
  CHECK(threw);
}

void crc_and_garbage() {
  CHECK(kinema::crc16(reinterpret_cast<const std::uint8_t*>("123456789"), 9) == 0x29B1);
  kinema::SerialDecoder decoder;
  unsigned state = 1;
  for (int i = 0; i < 200'000; ++i) {
    state = state * 1103515245U + 12345U;
    CHECK(!decoder.feed(static_cast<std::uint8_t>(state >> 16U)));
  }
  CHECK(decoder.errors() > 0);
}

kinema::CanFrame frame(std::uint32_t id, std::uint8_t fill) {
  kinema::CanFrame out{};
  out.id = id;
  out.len = 8;
  std::memset(out.data, fill, sizeof out.data);
  return out;
}

void can_needs_every_part_in_order() {
  kinema::CanAssembler can;
  CHECK(!can.feed(frame(0x100, 1)));
  CHECK(!can.feed(frame(0x7FF, 9)));  // unrelated traffic is fine
  CHECK(!can.feed(frame(0x110, 2)));
  CHECK(!can.feed(frame(0x111, 3)));
  const auto sample = can.feed(frame(0x120, 4));
  CHECK(sample && sample->adc[3] == 0x0404 && sample->position_um[1] == 0x03030303);
  CHECK(can.errors() == 0);
  CHECK(!can.feed(frame(0x100, 1)));
  CHECK(!can.feed(frame(0x111, 3)));  // 0x110 was lost
  CHECK(!can.feed(frame(0x120, 4)));
  CHECK(can.errors() == 1);
}

void worker_stops_and_sees_hangup() {
  int fds[2];
  CHECK(::pipe(fds) == 0);
  {
    kinema::IngestWorker worker(fds[0], kinema::Framing::kSerial, 64);
    CHECK(worker.link_up());
    worker.stop();
    worker.stop();
  }
  kinema::IngestWorker worker(fds[0], kinema::Framing::kSerial, 64);
  ::close(fds[1]);
  for (int i = 0; i < 200 && worker.link_up(); ++i) {
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  CHECK(!worker.link_up());
  ::close(fds[0]);
}

}  // namespace

int main() {
  ring_keeps_order_across_threads();
  ring_refuses_when_full();
  crc_and_garbage();
  can_needs_every_part_in_order();
  worker_stops_and_sees_hangup();
  std::puts("native tests passed");
}
