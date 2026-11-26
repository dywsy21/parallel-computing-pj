#pragma once

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstddef>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace bench {

using Clock = std::chrono::steady_clock;

inline double milliseconds(Clock::duration duration) {
    return std::chrono::duration<double, std::milli>(duration).count();
}

// The first (size % parts) ranges get one extra element.
inline std::size_t boundary(std::size_t size, std::size_t parts, std::size_t rank) {
    return rank * (size / parts) + std::min(rank, size % parts);
}

inline std::size_t number(std::string_view text, std::string_view label,
                          std::size_t minimum, std::size_t maximum) {
    std::size_t result = 0;
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc{} || end != text.data() + text.size() ||
        result < minimum || result > maximum) {
        throw std::invalid_argument(std::string(label) + " must be in [" +
                                    std::to_string(minimum) + ", " +
                                    std::to_string(maximum) + "]");
    }
    return result;
}

inline std::vector<std::size_t> sizes(std::string_view text, std::size_t maximum) {
    std::vector<std::size_t> result;
    for (;;) {
        const auto comma = text.find(',');
        result.push_back(number(text.substr(0, comma), "size", 1, maximum));
        if (comma == std::string_view::npos) {
            return result;
        }
        text.remove_prefix(comma + 1);
    }
}

}  // namespace bench
