#pragma once
#include <stdint.h>
#include <string>

extern unsigned long fakeMillis;
inline unsigned long millis() { return fakeMillis; }

class FakeSerial {
 public:
  std::string output;
  void print(const char* value) { output += value; }
  void print(char value) { output += value; }
  void print(unsigned char value) { output += std::to_string((unsigned int)value); }
  void print(int value) { output += std::to_string(value); }
  void println(const char* value) { print(value); output += '\n'; }
  void println(unsigned char value) { print(value); output += '\n'; }
  void println(int value) { print(value); output += '\n'; }
  void println() { output += '\n'; }
};

extern FakeSerial Serial;
