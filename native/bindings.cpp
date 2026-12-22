#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>

#include <memory>
#include <stdexcept>
#include <string>

#include "ingest.hpp"

namespace py = pybind11;

PYBIND11_MODULE(_native, m) {
  m.doc() = "Telemetry ingest worker";
  PYBIND11_NUMPY_DTYPE(kinema::Sample, host_ns, device_us, seq, status, position_um, velocity,
                       current_ma, adc);
  m.attr("SAMPLE_DTYPE") = py::dtype::of<kinema::Sample>();

  m.def("crc16", [](const py::bytes& data) {
    const std::string bytes = data;
    return kinema::crc16(reinterpret_cast<const std::uint8_t*>(bytes.data()), bytes.size());
  });

  py::class_<kinema::IngestWorker>(m, "IngestWorker")
      .def(py::init([](int fd, const std::string& framing, std::size_t capacity) {
             if (framing != "serial" && framing != "can") {
               throw std::invalid_argument("framing must be 'serial' or 'can'");
             }
             const auto kind = framing == "can" ? kinema::Framing::kCan : kinema::Framing::kSerial;
             return std::make_unique<kinema::IngestWorker>(fd, kind, capacity);
           }),
           py::arg("fd"), py::arg("framing"), py::arg("capacity") = 1 << 15)
      .def("stop", &kinema::IngestWorker::stop, py::call_guard<py::gil_scoped_release>())
      .def("drain",
           [](kinema::IngestWorker& self) {
             // The GIL makes the caller the ring's single consumer.
             py::array_t<kinema::Sample> out(static_cast<py::ssize_t>(self.queued()));
             self.drain(out.mutable_data(), static_cast<std::size_t>(out.size()));
             return out;
           })
      .def("stats",
           [](const kinema::IngestWorker& self) {
             const auto s = self.stats();
             py::dict out;
             out["samples"] = s.samples;
             out["overflow"] = s.overflow;
             out["sequence_lost"] = s.sequence_lost;
             out["bad_packets"] = s.bad_packets;
             out["queued"] = s.queued;
             return out;
           })
      .def_property_readonly("link_up", &kinema::IngestWorker::link_up);
}
