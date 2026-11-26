#include "benchmark.hpp"

#include <barrier>
#include <bit>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <latch>
#include <random>
#include <span>
#include <thread>
#include <utility>

namespace {

using Value = std::int32_t;
using Run = std::span<const Value>;

void merge_runs(Run left, Run right, Value* output) {
    std::size_t i = 0;
    std::size_t j = 0;
    while (i < left.size() && j < right.size()) {
        *output++ = left[i] <= right[j] ? left[i++] : right[j++];
    }
    output = std::copy(left.begin() + i, left.end(), output);
    std::copy(right.begin() + j, right.end(), output);
}

void sort_run(std::span<Value> data, std::span<Value> scratch) {
    constexpr std::size_t run_size = 32;
    for (std::size_t begin = 0; begin < data.size(); begin += run_size) {
        const auto end = std::min(begin + run_size, data.size());
        for (std::size_t i = begin + 1; i < end; ++i) {
            const auto value = data[i];
            auto j = i;
            while (j > begin && data[j - 1] > value) {
                data[j] = data[j - 1];
                --j;
            }
            data[j] = value;
        }
    }

    auto source = data;
    auto target = scratch;
    for (auto width = run_size; width < data.size(); width *= 2) {
        for (std::size_t begin = 0; begin < data.size(); begin += 2 * width) {
            const auto middle = std::min(begin + width, data.size());
            const auto end = std::min(begin + 2 * width, data.size());
            merge_runs(source.subspan(begin, middle - begin),
                       source.subspan(middle, end - middle), target.data() + begin);
        }
        std::swap(source, target);
    }
    if (source.data() != data.data()) {
        std::copy(source.begin(), source.end(), data.begin());
    }
}

// The first k outputs use i elements of left and k-i of right.
// A tie belongs to left first, including at a boundary between threads.
std::size_t left_prefix(Run left, Run right, std::size_t k) {
    std::size_t low = k > right.size() ? k - right.size() : 0;
    std::size_t high = std::min(k, left.size());
    for (;;) {
        const auto i = low + (high - low) / 2;
        const auto j = k - i;
        if (i > 0 && j < right.size() && left[i - 1] > right[j]) {
            high = i - 1;
        } else if (j > 0 && i < left.size() && right[j - 1] >= left[i]) {
            low = i + 1;
        } else {
            return i;
        }
    }
}

void parallel_merge_sort(std::vector<Value>& data, std::vector<Value>& scratch,
                         std::size_t threads) {
    if (threads == 1) {
        sort_run(data, scratch);
        return;
    }

    std::barrier round_done(static_cast<std::ptrdiff_t>(threads));
    const auto edge = [&](std::size_t rank) { return bench::boundary(data.size(), threads, rank); };
    const auto run_thread = [&](std::size_t rank) {
        const auto begin = edge(rank);
        const auto end = edge(rank + 1);
        sort_run(std::span(data).subspan(begin, end - begin),
                 std::span(scratch).subspan(begin, end - begin));
        round_done.arrive_and_wait();

        auto source = std::span(data);
        auto target = std::span(scratch);
        for (std::size_t stride = 1; stride < threads; stride *= 2) {
            const auto group = rank / (2 * stride) * (2 * stride);
            const auto start = edge(group);
            const auto middle = edge(std::min(group + stride, threads));
            const auto stop = edge(std::min(group + 2 * stride, threads));
            const auto left = source.subspan(start, middle - start);
            const auto right = source.subspan(middle, stop - middle);
            const auto output_begin = begin - start;
            const auto output_end = end - start;
            const auto a_begin = left_prefix(left, right, output_begin);
            const auto a_end = left_prefix(left, right, output_end);
            const auto b_begin = output_begin - a_begin;
            const auto b_end = output_end - a_end;

            merge_runs(left.subspan(a_begin, a_end - a_begin),
                       right.subspan(b_begin, b_end - b_begin), target.data() + begin);
            round_done.arrive_and_wait();
            std::swap(source, target);
        }
    };

    std::latch start(1);
    bool launched = false;
    std::vector<std::jthread> workers;
    workers.reserve(threads - 1);
    try {
        for (std::size_t rank = 1; rank < threads; ++rank) {
            workers.emplace_back([&, rank] {
                start.wait();
                if (launched) {
                    run_thread(rank);
                }
            });
        }
    } catch (...) {
        start.count_down();
        throw;
    }
    launched = true;
    start.count_down();
    run_thread(0);
    for (auto& worker : workers) {
        worker.join();
    }

    if (std::bit_width(threads - 1) % 2 != 0) {
        data.swap(scratch);
    }
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 4 && argc != 5) {
            std::cerr << "Usage: merge_sort ITEMS THREADS REPEATS [WARMUPS]\n";
            return 2;
        }
        const auto size = bench::number(argv[1], "items", 1, 100'000'000);
        const auto threads = bench::number(argv[2], "threads", 1, std::min(size, std::size_t{256}));
        const auto repeats = bench::number(argv[3], "repeats", 1, 10'000);
        const auto warmups = argc == 5 ? bench::number(argv[4], "warmups", 0, 10'000) : 2;

        std::mt19937 random(2026);
        std::vector<Value> input(size);
        for (auto& value : input) {
            value = static_cast<Value>(random() & 0xffff) - 32768;
        }
        auto reference = input;
        std::sort(reference.begin(), reference.end());
        std::vector<Value> data(size);
        std::vector<Value> scratch(size);

        std::cout << "size,threads,trial,elapsed_ms\n" << std::fixed << std::setprecision(6);
        for (std::size_t trial = 0; trial < warmups + repeats; ++trial) {
            std::copy(input.begin(), input.end(), data.begin());
            const auto start = bench::Clock::now();
            parallel_merge_sort(data, scratch, threads);
            const auto elapsed = bench::milliseconds(bench::Clock::now() - start);
            if (data != reference) {
                throw std::runtime_error("sorted array differs from the reference");
            }
            if (trial >= warmups) {
                std::cout << size << ',' << threads << ',' << trial - warmups + 1 << ','
                          << elapsed << '\n';
            }
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
