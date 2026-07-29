#include <array>
#include <cstdint>
#include <iostream>

int main() {
  constexpr std::array<std::int8_t, 4> values{1, -2, 3, -4};
  int sum = 0;
  for (const auto value : values) {
    sum += value;
  }
  if (sum != -2) {
    std::cerr << "VARP_NATIVE_PROBE FAIL sum=" << sum << '\n';
    return 1;
  }
  std::cout << "VARP_NATIVE_PROBE PASS sum=" << sum << '\n';
  return 0;
}
