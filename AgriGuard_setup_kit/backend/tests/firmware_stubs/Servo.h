#pragma once
#include <Arduino.h>
#include <vector>

struct ServoEvent {
  char action;
  int servo;
  int value;
  unsigned long at;
};

extern std::vector<ServoEvent> servoEvents;
extern int servoNextId;

class Servo {
 public:
  Servo() : id_(servoNextId++) {}
  uint8_t attach(int pin) {
    servoEvents.push_back(ServoEvent{'A', id_, pin, fakeMillis});
    attached_ = true;
    return 1;
  }
  void detach() {
    servoEvents.push_back(ServoEvent{'D', id_, 0, fakeMillis});
    attached_ = false;
  }
  bool attached() const { return attached_; }
  void write(int angle) { servoEvents.push_back(ServoEvent{'W', id_, angle, fakeMillis}); }

 private:
  int id_;
  bool attached_ = false;
};
