#include <cmath>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <string>
#include <vector>

#include <Arduino.h>
#include <Servo.h>

#ifndef ARM_COMMISSIONING_PLANNER_FIXTURE
#define ARM_COMMISSIONING_PLANNER_FIXTURE 0
#endif

#ifndef ARM_TEST_BAD_START
#define ARM_TEST_BAD_START 0
#endif

#if ARM_COMMISSIONING_PLANNER_FIXTURE || ARM_TEST_BAD_START
#ifndef ENABLE_ARM_COMMISSIONING
#define ENABLE_ARM_COMMISSIONING 1
#endif
#endif

unsigned long fakeMillis = 1000;
FakeSerial Serial;
std::vector<ServoEvent> servoEvents;
int servoNextId = 0;

#include "../../firmware/agriguard_setup/arm.h"

static void require(bool condition, const char* message) {
  if (!condition) {
    std::cerr << "FAIL: " << message << std::endl;
    std::exit(1);
  }
}

static size_t countEvents(char action) {
  size_t count = 0;
  for (size_t i = 0; i < servoEvents.size(); i++) {
    if (servoEvents[i].action == action) count++;
  }
  return count;
}

static void teach(const char* command) {
  require(armHandle(command, true), "TEACH command was not consumed");
  require(arm::state() == std::string("PARTIAL"), "TEACH did not leave the arm partial");
}

static void initAndRun() {
  require(armHandle("ARMPOSE,INIT", true), "INIT command was not consumed");
  require(arm::state() == std::string("MOVING"), "INIT did not start a trajectory");
  for (int i = 0; i < 5; i++) {
    fakeMillis += ARM_UPDATE_PERIOD_MS;
    armUpdate();
  }
  const uint8_t activeJoint = arm::ORDER[arm::initIdx];
  const float positionBeforeDuplicate = arm::position[activeJoint];
  const float velocityBeforeDuplicate = arm::velocity;
  const unsigned long lastStepBeforeDuplicate = arm::lastStep;
  const size_t eventsBeforeDuplicate = servoEvents.size();
  Serial.output.clear();
  require(armHandle("ARMPOSE,INIT", true), "duplicate INIT was not consumed");
  require(arm::state() == std::string("MOVING"), "duplicate INIT changed trajectory state");
  require(arm::initIdx == 0, "duplicate INIT reset the active joint");
  require(std::fabs(arm::position[activeJoint] - positionBeforeDuplicate) < 0.0001f,
          "duplicate INIT reset the trusted position");
  require(std::fabs(arm::velocity - velocityBeforeDuplicate) < 0.0001f,
          "duplicate INIT reset the trajectory velocity");
  require(arm::lastStep == lastStepBeforeDuplicate, "duplicate INIT restarted the trajectory clock");
  require(servoEvents.size() == eventsBeforeDuplicate, "duplicate INIT wrote another servo command");
  require(Serial.output.find("ERR,ARM_DENIED,BUSY") != std::string::npos,
          "duplicate INIT did not report BUSY");

  float previousVelocity = arm::velocity;
  bool sawFractionalPosition = false;
  unsigned long previousIndexAt = fakeMillis;
  uint8_t previousIndex = arm::initIdx;
  for (unsigned long elapsed = 0; elapsed < 60000; elapsed += ARM_UPDATE_PERIOD_MS) {
    float positionBeforeUpdate[5];
    for (uint8_t i = 0; i < arm::N; i++) positionBeforeUpdate[i] = arm::position[i];
    size_t eventsBeforeUpdate = servoEvents.size();
    fakeMillis += ARM_UPDATE_PERIOD_MS;
    armUpdate();
    require(std::fabs(arm::velocity) <= ARM_MAX_SPEED_DPS + 0.001f, "speed limit exceeded");
    float acceleration = std::fabs(arm::velocity - previousVelocity) /
                         ((float)ARM_UPDATE_PERIOD_MS / 1000.0f);
    if (acceleration > ARM_MAX_ACCEL_DPS2 + 0.01f) {
      std::cerr << "acceleration=" << acceleration << " previous=" << previousVelocity
                << " current=" << arm::velocity << " index=" << (int)arm::initIdx
                << " state=" << arm::state() << std::endl;
      require(false, "acceleration limit exceeded");
    }
    previousVelocity = arm::velocity;
    if (arm::trajectoryActive && arm::initIdx < arm::N) {
      float p = arm::position[arm::ORDER[arm::initIdx]];
      if (std::fabs(p - std::floor(p + 0.5f)) > 0.001f) sawFractionalPosition = true;
    }
    if (arm::initIdx > previousIndex) {
      uint8_t completed = arm::ORDER[previousIndex];
      require(positionBeforeUpdate[completed] == arm::START[completed] &&
              arm::cur[completed] == arm::START[completed],
              "joint sequence advanced before the active joint reached its target");
      for (uint8_t index = previousIndex + 1; index < arm::initIdx; index++) {
        uint8_t joint = arm::ORDER[index];
        require(positionBeforeUpdate[joint] == arm::START[joint],
                "joint sequence skipped an active joint");
        for (size_t event = eventsBeforeUpdate; event < servoEvents.size(); event++) {
          require(servoEvents[event].action != 'W' || servoEvents[event].servo != joint,
                  "already-targeted joint received a servo write");
        }
      }
      require(fakeMillis - previousIndexAt >= ARM_JOINT_SETTLE_MS,
              "settling pause between joints was too short");
      previousIndex = arm::initIdx;
      previousIndexAt = fakeMillis;
    }
    if (arm::state() == std::string("INITIALIZED")) break;
  }
  require(arm::state() == std::string("INITIALIZED"), "trajectory did not finish");
  for (uint8_t i = 0; i < arm::N; i++) {
    require(arm::cur[i] == arm::START[i], "INITIALIZED preceded a final commanded target");
  }
  require(sawFractionalPosition, "trajectory did not use fractional internal positions");
  require(Serial.output.find("ARMSTATE,INITIALIZED") != std::string::npos,
          "completed trajectory did not report INITIALIZED");
}

static double checkCommandRates(size_t begin) {
  double worstRate = 0.0;
  for (int id = 0; id < 5; id++) {
    std::vector<std::pair<unsigned long, int> > commands;
    for (size_t i = begin; i < servoEvents.size(); i++) {
      if (servoEvents[i].action == 'W' && servoEvents[i].servo == id) {
        commands.push_back(std::make_pair(servoEvents[i].at, servoEvents[i].value));
      }
    }
    for (size_t i = 1; i < commands.size(); i++) {
      double seconds = (commands[i].first - commands[i - 1].first) / 1000.0;
      require(seconds > 0.0, "servo command timestamps did not advance");
      int delta = commands[i].second - commands[i - 1].second;
      require(std::abs(delta) <= 1, "planner emitted a multi-degree catch-up step");
      require(seconds + 0.000001 >= std::abs(delta) / ARM_MAX_SPEED_DPS,
              "integer servo command interval exceeded the configured rate");
      double rate = delta / seconds;
      double magnitude = std::fabs(rate);
      if (magnitude > worstRate) worstRate = magnitude;
      if (magnitude > ARM_MAX_SPEED_DPS + 0.05) {
        std::cerr << "command rate=" << rate << " servo=" << id
                  << " from=" << commands[i - 1].second << " to=" << commands[i].second
                  << " at=" << commands[i - 1].first << "," << commands[i].first << std::endl;
        require(false, "integer servo command rate exceeded speed limit");
      }
    }
  }
  return worstRate;
}

static void printCommandTrace(size_t begin, size_t end) {
  for (size_t i = begin; i < end; i++) {
    const ServoEvent& event = servoEvents[i];
    if (event.action == 'W') {
      std::cout << "TRACE joint=" << event.servo << " t_ms=" << event.at
                << " commanded_angle=" << event.value << std::endl;
    }
  }
}

static void checkSequentialWrites(size_t begin);

static void runIrregularTimingTrace() {
  require(armHandle("ARMPOSE,DETACH", true), "DETACH before irregular trace failed");
  fakeMillis = std::numeric_limits<unsigned long>::max() - 1500UL;
  const size_t teachBegin = servoEvents.size();
  teach("ARMPOSE,TEACH,60,110,70,100,90");
  const size_t motionBegin = servoEvents.size();
  require(armHandle("ARMPOSE,INIT", true), "INIT for irregular trace failed");

  const unsigned long deltas[] = {1, 19, 20, 47, 500, 1300, 2, 98, 7, 73};
  const size_t deltaCount = sizeof(deltas) / sizeof(deltas[0]);
  unsigned long lastVelocityChangeAt = fakeMillis;
  float previousVelocity = arm::velocity;
  float previousPosition[5];
  for (uint8_t i = 0; i < arm::N; i++) previousPosition[i] = arm::position[i];
  bool sawMillisWrap = false;
  for (unsigned long tick = 0; tick < 100000 && arm::state() != std::string("INITIALIZED"); tick++) {
    const size_t eventsBefore = servoEvents.size();
    unsigned long priorTime = fakeMillis;
    fakeMillis += deltas[tick % deltaCount];
    if (fakeMillis < priorTime) sawMillisWrap = true;
    armUpdate();

    size_t writesThisTick = 0;
    for (size_t i = eventsBefore; i < servoEvents.size(); i++) {
      if (servoEvents[i].action == 'W') writesThisTick++;
    }
    require(writesThisTick <= 1, "one planner update emitted multiple catch-up writes");
    require(std::fabs(arm::velocity) <= ARM_MAX_SPEED_DPS + 0.001f,
            "irregular tick exceeded continuous speed limit");
    if (std::fabs(arm::velocity - previousVelocity) > 0.0001f) {
      unsigned long velocityElapsed = fakeMillis - lastVelocityChangeAt;
      require(velocityElapsed > 0, "velocity changed without elapsed time");
      double acceleration = std::fabs(arm::velocity - previousVelocity) /
                           ((double)velocityElapsed / 1000.0);
      require(acceleration <= ARM_MAX_ACCEL_DPS2 + 0.01,
              "irregular tick exceeded continuous acceleration limit");
      previousVelocity = arm::velocity;
      lastVelocityChangeAt = fakeMillis;
    }
    if (arm::trajectoryActive && arm::initIdx < arm::N) {
      uint8_t joint = arm::ORDER[arm::initIdx];
      float position = arm::position[joint];
      float target = arm::START[joint];
      if (target > previousPosition[joint]) {
        require(position >= previousPosition[joint] - 0.0001f &&
                position <= target + 0.0001f, "positive trajectory reversed or overshot");
      } else if (target < previousPosition[joint]) {
        require(position <= previousPosition[joint] + 0.0001f &&
                position >= target - 0.0001f, "negative trajectory reversed or overshot");
      }
      previousPosition[joint] = position;
    }
  }
  require(arm::state() == std::string("INITIALIZED"),
          "irregular-tick trajectory did not finish");
  require(sawMillisWrap, "irregular-tick trace did not cross millis rollover");
  double worstRate = checkCommandRates(teachBegin);
  checkSequentialWrites(motionBegin);
  printCommandTrace(teachBegin, servoEvents.size());
  std::cout << "WORST_INTEGER_COMMAND_RATE_DPS=" << worstRate << std::endl;
  std::cout << "QUANTIZED_ACCELERATION=staircase; no continuous-acceleration claim"
            << std::endl;
}

static void checkSequentialWrites(size_t begin) {
  int activeServo = -1;
  unsigned long lastWriteAt = 0;
  unsigned long lastServoEnd = 0;
  bool seen[5] = {false, false, false, false, false};
  for (size_t i = begin; i < servoEvents.size(); i++) {
    const ServoEvent& event = servoEvents[i];
    if (event.action != 'W') continue;
    if (event.servo != activeServo) {
      if (activeServo >= 0) {
        require(event.servo == activeServo + 1, "joint movement order was not sequential");
        require(event.at - lastServoEnd >= ARM_JOINT_SETTLE_MS,
                "next joint started before the settling pause");
      }
      activeServo = event.servo;
      seen[activeServo] = true;
    }
    lastWriteAt = event.at;
    lastServoEnd = lastWriteAt;
  }
  for (int i = 0; i < 5; i++) require(seen[i], "expected joint did not move");
}

static void runStopBeforeGatedOutput() {
  require(armHandle("ARMPOSE,DETACH", true), "DETACH before STOP gate test failed");
  teach("ARMPOSE,TEACH,60,100,70,100,85");
  require(armHandle("ARMPOSE,INIT", true), "INIT for STOP gate test failed");

  uint8_t joint = arm::ORDER[arm::initIdx];
  require(joint == 0, "STOP gate test did not start at the base joint");
  arm::position[joint] = 59.4f;
  arm::velocity = -10.0f;
  arm::lastStep = fakeMillis;
  arm::lastCommandAt[joint] = fakeMillis - 79UL;
  size_t writesBefore = countEvents('W');
  fakeMillis += ARM_UPDATE_PERIOD_MS;
  armUpdate();
  require(countEvents('W') == writesBefore,
          "rate-gated setpoint was emitted before its minimum interval");
  require(arm::cur[joint] == 60, "rate-gated output changed the held commanded angle");

  size_t detachedBefore = countEvents('D');
  armStop();
  require(arm::state() == std::string("PARTIAL"), "STOP did not cancel pending gated output");
  fakeMillis += ARM_UPDATE_PERIOD_MS;
  for (int i = 0; i < 100; i++) {
    fakeMillis += ARM_UPDATE_PERIOD_MS;
    armUpdate();
  }
  require(countEvents('W') == writesBefore, "STOP allowed a pending gated output to resume");
  require(countEvents('D') == detachedBefore, "STOP detached during gated-output cancellation");
}

static void runDefaultDenialTests() {
  armInit();
  armUpdate();
  require(servoEvents.empty(), "default-deny build moved or attached during boot");
  require(arm::state() == std::string("DETACHED"), "default-deny boot state was not detached");

  Serial.output.clear();
  require(armHandle("ARMPOSE,TEACH,41,100,65,90,85", true),
          "default-deny TEACH was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,COMMISSIONING_DISABLED") != std::string::npos,
          "default-deny TEACH did not report COMMISSIONING_DISABLED");
  require(servoEvents.empty(), "default-deny TEACH attached or wrote a servo");
  require(arm::state() == std::string("DETACHED"),
          "default-deny TEACH changed arm state");

  Serial.output.clear();
  require(armHandle("ARMPOSE,INIT", true),
          "default-deny INIT was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,COMMISSIONING_DISABLED") != std::string::npos,
          "default-deny INIT did not report COMMISSIONING_DISABLED");
  require(servoEvents.empty(), "default-deny INIT attached or wrote a servo");
  require(arm::state() == std::string("DETACHED"),
          "default-deny INIT changed arm state");
  std::cout << "default-deny arm harness passed" << std::endl;
}

static void requireDetachedStartup() {
  const int pins[5] = {10, 13, 46, 45, 44};
  const int start[5] = {ARM_POSE_BASE, ARM_POSE_ELBOW, ARM_POSE_WRIST_PITCH,
                        ARM_POSE_WRIST_ROLL, ARM_POSE_GRIPPER};
  Serial.output.clear();
  size_t begin = servoEvents.size();
  require(armHandle("ARMPOSE,INIT", true), "detached INIT was not consumed");
  require(arm::state() == std::string("INITIALIZED"),
          "detached INIT did not finish the command sequence");
  require(!arm::positionTrusted, "detached INIT trusted an unmeasured position");
  require(!arm::trajectoryActive, "detached INIT started the speed-limited planner");
  require(arm::initialized, "detached INIT did not set initialized");
  require(arm::initIdx == arm::N, "detached INIT did not mark every joint commanded");
  require(Serial.output.find("ACK,ARMPOSE,INIT") != std::string::npos,
          "detached INIT was not acknowledged");
  require(Serial.output.find("ARMSTATE,INITIALIZED") != std::string::npos,
          "detached INIT did not report INITIALIZED");
  for (int id = 0; id < 5; id++) {
    bool wrote = false;
    bool attached = false;
    for (size_t i = begin; i < servoEvents.size(); i++) {
      if (servoEvents[i].servo != id) continue;
      if (servoEvents[i].action == 'W' && servoEvents[i].value == start[id]) wrote = true;
      if (servoEvents[i].action == 'A') {
        require(wrote, "startup target was not written before attach");
        require(servoEvents[i].value == pins[id], "startup attach pin changed");
        attached = true;
        break;
      }
    }
    require(attached, "startup joint did not attach");
    require(arm::cur[id] == start[id], "startup commanded angle was not stored");
  }
  size_t after = servoEvents.size();
  Serial.output.clear();
  require(armHandle("ARMPOSE,INIT", true), "repeated INIT was not consumed");
  require(arm::state() == std::string("INITIALIZED"), "repeated INIT changed state");
  require(!arm::positionTrusted, "repeated INIT trusted position");
  require(servoEvents.size() == after, "repeated INIT wrote another servo command");
  require(Serial.output.find("ACK,ARMPOSE,INIT") != std::string::npos,
          "repeated INIT was not acknowledged");
  require(Serial.output.find("ERR,") == std::string::npos, "repeated INIT reported an error");
}

static void runBadStartTests() {
  armInit();
  armUpdate();
  require(servoEvents.empty(), "bad-start build moved during boot");
  require(arm::state() == std::string("DETACHED"), "bad-start boot state was not detached");
  Serial.output.clear();
  require(armHandle("ARMPOSE,INIT", true), "out-of-bounds INIT was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,TARGET_OUT_OF_BOUNDS") != std::string::npos,
          "out-of-bounds INIT did not reject before attachment");
  require(servoEvents.empty(), "out-of-bounds INIT attached or wrote a servo");
  require(arm::state() == std::string("DETACHED"), "out-of-bounds INIT changed arm state");
  require(!arm::positionTrusted, "out-of-bounds INIT trusted position");
  require(!arm::initialized, "out-of-bounds INIT set initialized");
  std::cout << "bad-start arm harness passed" << std::endl;
}

static void runPlannerFixture() {
  armInit();
  armUpdate();
  require(servoEvents.empty(), "arm moved or attached during boot");
  require(arm::state() == std::string("DETACHED"), "boot state was not detached");

  Serial.output.clear();
  require(armHandle("ARMPOSE,INIT", false), "moving-robot INIT was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,ROBOT_MOVING") != std::string::npos,
          "moving-robot INIT was not rejected");
  require(servoEvents.empty(), "moving-robot INIT attached or wrote a servo");
  require(arm::state() == std::string("DETACHED"), "moving-robot INIT changed arm state");

  arm::attached[0] = true;
  Serial.output.clear();
  size_t beforePartial = servoEvents.size();
  require(armHandle("ARMPOSE,INIT", true), "partial-attachment INIT was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,PARTIAL_ATTACHMENT") != std::string::npos,
          "partial attachment was accepted");
  require(servoEvents.size() == beforePartial, "partial attachment INIT moved a servo");
  require(!arm::initialized, "partial attachment became initialized");
  arm::attached[0] = false;

  for (uint8_t i = 0; i < arm::N; i++) arm::attached[i] = true;
  Serial.output.clear();
  size_t beforeUnknown = servoEvents.size();
  require(armHandle("ARMPOSE,INIT", true), "untrusted attached INIT was not consumed");
  require(Serial.output.find("ERR,ARM_DENIED,NOT_READY") != std::string::npos,
          "untrusted attached INIT did not report NOT_READY");
  require(servoEvents.size() == beforeUnknown, "untrusted attached INIT moved a servo");
  require(!arm::initialized, "untrusted attached INIT became initialized");
  for (uint8_t i = 0; i < arm::N; i++) arm::attached[i] = false;

  requireDetachedStartup();
  require(armHandle("ARMPOSE,DETACH", true), "DETACH after detached startup failed");
  require(arm::state() == std::string("DETACHED"), "DETACH did not clear startup attachment");
  servoEvents.clear();

  teach("ARMPOSE,TEACH,60,90,100,80,100");
  require(countEvents('A') == 5 && countEvents('W') == 5, "TEACH did not attach all joints");
  const int pins[5] = {10, 13, 46, 45, 44};
  const int taught[5] = {60, 90, 100, 80, 100};
  for (int id = 0; id < 5; id++) {
    bool wroteBeforeAttach = false;
    bool attached = false;
    for (size_t i = 0; i < servoEvents.size(); i++) {
      if (servoEvents[i].servo != id) continue;
      if (servoEvents[i].action == 'W' && servoEvents[i].value == taught[id]) wroteBeforeAttach = true;
      if (servoEvents[i].action == 'A') {
        require(wroteBeforeAttach, "taught pulse was not written before attach");
        require(servoEvents[i].value == pins[id], "servo pin mapping changed");
        attached = true;
        break;
      }
    }
    require(attached, "taught joint did not attach");
  }

  size_t motionBegin = servoEvents.size();
  Serial.output.clear();
  initAndRun();
  double worstRate = checkCommandRates(0);
  printCommandTrace(0, servoEvents.size());
  std::cout << "WORST_INTEGER_COMMAND_RATE_DPS=" << worstRate << std::endl;
  checkSequentialWrites(motionBegin);
  require(Serial.output.find("ARMPOS,") != std::string::npos,
          "intermediate commanded angles were not reported");

  require(armHandle("ARMPOSE,DETACH", true), "DETACH was not consumed");
  size_t beforeStopTest = servoEvents.size();
  teach("ARMPOSE,TEACH,60,100,100,80,100");
  require(armHandle("ARMPOSE,INIT", true), "second INIT was not consumed");
  for (int i = 0; i < 60; i++) {
    fakeMillis += ARM_UPDATE_PERIOD_MS;
    armUpdate();
  }
  require(countEvents('W') > 10, "synthetic motion did not issue intermediate commands");
  size_t beforeStop = countEvents('W');
  uint8_t heldBase = arm::cur[0];
  armStop();
  require(arm::state() == std::string("PARTIAL"), "STOP did not cancel the trajectory");
  require(arm::cur[0] == heldBase, "STOP changed the last commanded angle");
  size_t detachedAtStop = countEvents('D');
  for (int i = 0; i < 100; i++) {
    fakeMillis += ARM_UPDATE_PERIOD_MS;
    armUpdate();
  }
  require(countEvents('W') == beforeStop, "STOP motion continued without a new command");
  require(countEvents('D') == detachedAtStop, "STOP detached a loaded arm");
  require(servoEvents.size() > beforeStopTest, "STOP scenario did not run");

  require(armHandle("ARMPOSE,DETACH", true), "DETACH after STOP was not consumed");
  requireDetachedStartup();
  require(!arm::positionTrusted, "second detached startup trusted position");
  require(armHandle("ARMPOSE,DETACH", true), "DETACH after second startup failed");

  teach("ARMPOSE,TEACH,40,103,90,90,85");
  size_t smallMoveBegin = servoEvents.size();
  initAndRun();
  bool baseReachedTarget = false;
  for (size_t i = smallMoveBegin; i < servoEvents.size(); i++) {
    if (servoEvents[i].action == 'W' && servoEvents[i].servo == 0 &&
        servoEvents[i].value == 41) baseReachedTarget = true;
  }
  require(baseReachedTarget, "one-degree move did not reach its commanded target");
  require(armHandle("ARMPOSE,DETACH", true), "DETACH before skipped-joint test failed");
  teach("ARMPOSE,TEACH,40,100,90,90,85");
  initAndRun();
  runStopBeforeGatedOutput();
  runIrregularTimingTrace();
  std::cout << "firmware arm harness passed" << std::endl;
}

int main() {
#if ARM_TEST_BAD_START
  runBadStartTests();
#elif ARM_COMMISSIONING_PLANNER_FIXTURE
  runPlannerFixture();
#else
  runDefaultDenialTests();
#endif
  return 0;
}
