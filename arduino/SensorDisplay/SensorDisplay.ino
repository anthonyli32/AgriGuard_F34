#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <DHT.h>
DHT dht(24,DHT22);
Adafruit_SSD1306 display(128,64,&Wire,-1);
unsigned long lastRead=0;
void setup(){Serial.begin(115200);dht.begin();if(!display.begin(SSD1306_SWITCHCAPVCC,0x3C)){Serial.println("ERR,OLED");while(true){}}}
void loop(){if(millis()-lastRead<2000)return;lastRead=millis();int mq=analogRead(A0),flame=analogRead(A1);float t=dht.readTemperature(),h=dht.readHumidity();
Serial.print("SENSORS,");Serial.print(mq);Serial.print(',');Serial.print(flame);Serial.print(',');Serial.print(t);Serial.print(',');Serial.println(h);
display.clearDisplay();display.setTextSize(1);display.setTextColor(SSD1306_WHITE);display.setCursor(0,0);display.print("MQ2:");display.println(mq);display.print("Flame:");display.println(flame);display.print("Temp:");display.println(t);display.print("Humidity:");display.println(h);display.println("DISPLAY ONLY");display.display();}
