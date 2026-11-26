#include "benchmark.hpp"

#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <exception>
#include <iomanip>
#include <iostream>
#include <memory>
#include <random>
#include <span>
#include <system_error>
#include <thread>
#include <utility>

namespace {

using Word = std::uint32_t;
using Matrix = std::vector<Word>;
constexpr std::size_t max_size = 4096;

[[noreturn]] void socket_error(const char* operation) {
    throw std::system_error(errno, std::generic_category(), operation);
}

class Socket {
public:
    explicit Socket(int fd) : fd_(fd) {
        if (fd_ < 0) {
            socket_error("open socket");
        }
    }
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
    Socket(Socket&& other) noexcept : fd_(std::exchange(other.fd_, -1)) {}
    ~Socket() {
        if (fd_ >= 0) {
            close(fd_);
        }
    }
    int fd() const { return fd_; }

private:
    int fd_;
};

template <class Option>
void set_option(int fd, int level, int name, const Option& value) {
    if (setsockopt(fd, level, name, &value, sizeof(value)) < 0) {
        socket_error("setsockopt");
    }
}

void configure_stream(int fd) {
    const timeval timeout{120, 0};
    set_option(fd, SOL_SOCKET, SO_RCVTIMEO, timeout);
    set_option(fd, SOL_SOCKET, SO_SNDTIMEO, timeout);
    set_option(fd, IPPROTO_TCP, TCP_NODELAY, 1);
}

void wait_for(int fd, short events) {
    pollfd event{fd, events, 0};
    int ready;
    do {
        ready = poll(&event, 1, 30'000);
    } while (ready < 0 && errno == EINTR);
    if (ready < 0) {
        socket_error("poll");
    }
    if (ready == 0) {
        throw std::runtime_error("timed out waiting for a TCP connection");
    }
}

Socket listen_at(const char* address, std::size_t port, std::size_t workers) {
    Socket listener(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    set_option(listener.fd(), SOL_SOCKET, SO_REUSEADDR, 1);
    sockaddr_in location{};
    location.sin_family = AF_INET;
    location.sin_port = htons(static_cast<std::uint16_t>(port));
    if (inet_pton(AF_INET, address, &location.sin_addr) != 1) {
        throw std::invalid_argument("bind address must be an IPv4 address");
    }
    if (bind(listener.fd(), reinterpret_cast<sockaddr*>(&location), sizeof(location)) < 0) {
        socket_error("bind");
    }
    if (listen(listener.fd(), static_cast<int>(workers)) < 0) {
        socket_error("listen");
    }
    return listener;
}

Socket connect_to(const char* host, const char* port) {
    addrinfo hints{};
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* resolved = nullptr;
    const int status = getaddrinfo(host, port, &hints, &resolved);
    if (status != 0) {
        throw std::runtime_error(std::string(host) + ": " + gai_strerror(status));
    }
    const std::unique_ptr<addrinfo, decltype(&freeaddrinfo)> address(resolved, freeaddrinfo);
    Socket connection(socket(AF_INET, SOCK_STREAM, IPPROTO_TCP));
    const int fd = connection.fd();
    const int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) {
        socket_error("set non-blocking connect");
    }
    if (connect(fd, address->ai_addr, address->ai_addrlen) < 0) {
        if (errno != EINPROGRESS) {
            socket_error("connect");
        }
        wait_for(fd, POLLOUT);
        int error = 0;
        socklen_t length = sizeof(error);
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) < 0) {
            socket_error("getsockopt");
        }
        if (error != 0) {
            throw std::system_error(error, std::generic_category(), "connect");
        }
    }
    if (fcntl(fd, F_SETFL, flags) < 0) {
        socket_error("restore blocking I/O");
    }
    configure_stream(fd);
    return connection;
}

void send_all(int fd, std::span<const Word> words) {
    auto bytes = std::as_bytes(words);
    while (!bytes.empty()) {
        const auto sent = send(fd, bytes.data(), bytes.size(), 0);
        if (sent < 0 && errno == EINTR) {
            continue;
        }
        if (sent < 0) {
            socket_error("send");
        }
        if (sent == 0) {
            throw std::runtime_error("socket stopped accepting bytes");
        }
        bytes = bytes.subspan(static_cast<std::size_t>(sent));
    }
}

void receive_all(int fd, std::span<Word> words) {
    auto bytes = std::as_writable_bytes(words);
    while (!bytes.empty()) {
        const auto received = recv(fd, bytes.data(), bytes.size(), 0);
        if (received < 0 && errno == EINTR) {
            continue;
        }
        if (received < 0) {
            socket_error("recv");
        }
        if (received == 0) {
            throw std::runtime_error("peer disconnected during a message");
        }
        bytes = bytes.subspan(static_cast<std::size_t>(received));
    }
}

void to_network(std::span<Word> words) {
    for (auto& word : words) {
        word = htonl(word);
    }
}

void to_host(std::span<Word> words) {
    for (auto& word : words) {
        word = ntohl(word);
    }
}

void multiply_rows(const Matrix& a, const Matrix& b, Matrix& result,
                   std::size_t rows, std::size_t n) {
    constexpr std::size_t block = 64;
    std::fill(result.begin(), result.end(), 0);
    for (std::size_t ii = 0; ii < rows; ii += block) {
        for (std::size_t kk = 0; kk < n; kk += block) {
            for (std::size_t jj = 0; jj < n; jj += block) {
                const auto i_end = std::min(ii + block, rows);
                const auto k_end = std::min(kk + block, n);
                const auto j_end = std::min(jj + block, n);
                for (auto i = ii; i < i_end; ++i) {
                    const auto* a_row = a.data() + i * n;
                    auto* c_row = result.data() + i * n;
                    for (auto k = kk; k < k_end; ++k) {
                        const auto a_value = a_row[k];
                        const auto* b_row = b.data() + k * n;
                        for (auto j = jj; j < j_end; ++j) {
                            c_row[j] += a_value * b_row[j];
                        }
                    }
                }
            }
        }
    }
}

Matrix reference_product(const Matrix& a, const Matrix& b, std::size_t n) {
    Matrix transposed(n * n);
    Matrix result(n * n);
    for (std::size_t i = 0; i < n; ++i) {
        for (std::size_t j = 0; j < n; ++j) {
            transposed[j * n + i] = b[i * n + j];
        }
    }
    for (std::size_t i = 0; i < n; ++i) {
        for (std::size_t j = 0; j < n; ++j) {
            Word sum = 0;
            for (std::size_t k = 0; k < n; ++k) {
                sum += a[i * n + k] * transposed[j * n + k];
            }
            result[i * n + j] = sum;
        }
    }
    return result;
}

void serve_worker(int fd) {
    Matrix a;
    Matrix b;
    Matrix result;
    for (;;) {
        std::array<Word, 2> request{};
        receive_all(fd, request);
        to_host(request);
        const auto [n, rows] = request;
        if (n == 0 && rows == 0) {
            return;
        }
        if (n == 0 || n > max_size || rows == 0 || rows > n) {
            throw std::runtime_error("invalid matrix dimensions in request");
        }
        a.resize(rows * n);
        b.resize(n * n);
        result.resize(rows * n);
        receive_all(fd, a);
        receive_all(fd, b);
        to_host(a);
        to_host(b);
        const auto start = bench::Clock::now();
        multiply_rows(a, b, result, rows, n);
        const auto ns = static_cast<std::uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(bench::Clock::now() - start)
                .count());
        const std::array<Word, 2> response{htonl(static_cast<Word>(ns >> 32)),
                                           htonl(static_cast<Word>(ns))};
        to_network(result);
        send_all(fd, response);
        send_all(fd, result);
    }
}

double distribute(const std::vector<Socket>& workers, std::size_t n,
                  const Matrix& wire_a, const Matrix& wire_b, Matrix& result) {
    const auto count = workers.size();
    std::vector<std::exception_ptr> errors(count);
    std::vector<std::uint64_t> compute_ns(count);
    {
        std::vector<std::jthread> connections;
        connections.reserve(count);
        for (std::size_t rank = 0; rank < count; ++rank) {
            connections.emplace_back([&, rank] {
                try {
                    const auto start_row = bench::boundary(n, count, rank);
                    const auto rows = bench::boundary(n, count, rank + 1) - start_row;
                    const auto offset = start_row * n;
                    const auto items = rows * n;
                    const int fd = workers[rank].fd();
                    const std::array<Word, 2> request{htonl(static_cast<Word>(n)),
                                                      htonl(static_cast<Word>(rows))};
                    send_all(fd, request);
                    send_all(fd, std::span(wire_a).subspan(offset, items));
                    send_all(fd, wire_b);
                    std::array<Word, 2> response{};
                    receive_all(fd, response);
                    to_host(response);
                    compute_ns[rank] = (std::uint64_t{response[0]} << 32) | response[1];
                    auto chunk = std::span(result).subspan(offset, items);
                    receive_all(fd, chunk);
                    to_host(chunk);
                } catch (...) {
                    errors[rank] = std::current_exception();
                }
            });
        }
    }
    for (const auto& error : errors) {
        if (error) {
            std::rethrow_exception(error);
        }
    }
    return static_cast<double>(*std::max_element(compute_ns.begin(), compute_ns.end())) / 1e6;
}

void run_coordinator(const char* bind_address, std::size_t port, std::size_t count,
                     const std::vector<std::size_t>& sizes, std::size_t repeats,
                     std::size_t warmups) {
    if (count > *std::min_element(sizes.begin(), sizes.end())) {
        throw std::invalid_argument("worker count exceeds the number of rows");
    }
    std::vector<Socket> workers;
    workers.reserve(count);
    {
        const auto listener = listen_at(bind_address, port, count);
        std::cerr << "listening\n";
        for (std::size_t rank = 0; rank < count; ++rank) {
            wait_for(listener.fd(), POLLIN);
            workers.emplace_back(accept(listener.fd(), nullptr, nullptr));
            configure_stream(workers.back().fd());
        }
    }

    std::cout << "size,workers,trial,end_to_end_ms,max_compute_ms\n"
              << std::fixed << std::setprecision(6);
    for (const auto n : sizes) {
        std::mt19937 random(2026);
        Matrix a(n * n);
        Matrix b(n * n);
        for (auto& value : a) {
            value = random() % 10;
        }
        for (auto& value : b) {
            value = random() % 10;
        }
        const auto reference = reference_product(a, b, n);
        to_network(a);
        to_network(b);
        Matrix result(n * n);

        for (std::size_t trial = 0; trial < warmups + repeats; ++trial) {
            const auto start = bench::Clock::now();
            const auto compute = distribute(workers, n, a, b, result);
            const auto elapsed = bench::milliseconds(bench::Clock::now() - start);
            if (result != reference) {
                throw std::runtime_error("matrix differs from the reference at size " +
                                         std::to_string(n));
            }
            if (trial >= warmups) {
                std::cout << n << ',' << count << ',' << trial - warmups + 1 << ','
                          << elapsed << ',' << compute << '\n';
            }
        }
    }
    for (const auto& worker : workers) {
        send_all(worker.fd(), std::array<Word, 2>{});
    }
}

}  // namespace

int main(int argc, char** argv) {
    std::signal(SIGPIPE, SIG_IGN);
    try {
        const std::string_view role = argc > 1 ? argv[1] : "";
        if (role == "worker" && argc == 4) {
            bench::number(argv[3], "port", 1, 65535);
            const auto connection = connect_to(argv[2], argv[3]);
            serve_worker(connection.fd());
        } else if (role == "coordinator" && (argc == 7 || argc == 8)) {
            const auto port = bench::number(argv[3], "port", 1, 65535);
            const auto workers = bench::number(argv[4], "workers", 1, 128);
            const auto sizes = bench::sizes(argv[5], max_size);
            const auto repeats = bench::number(argv[6], "repeats", 1, 10'000);
            const auto warmups = argc == 8 ? bench::number(argv[7], "warmups", 0, 10'000) : 2;
            run_coordinator(argv[2], port, workers, sizes, repeats, warmups);
        } else {
            std::cerr << "Usage: matrix_multiply coordinator BIND_IP PORT WORKERS SIZES REPEATS [WARMUPS]\n"
                      << "       matrix_multiply worker COORDINATOR_HOST PORT\n";
            return 2;
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
