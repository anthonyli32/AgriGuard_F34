const byte PUMP_PIN=22; const bool ENABLE_TEST=false;
bool running=false;unsigned long started=0;
void setup(){digitalWrite(PUMP_PIN,LOW);pinMode(PUMP_PIN,OUTPUT);Serial.begin(115200);Serial.println("p:200ms pulse, s:stop; locked by default");}
void loop(){if(Serial.available()){char c=Serial.read();if(c=='s'){digitalWrite(PUMP_PIN,LOW);running=false;}if(c=='p'&&ENABLE_TEST&&!running){started=millis();running=true;digitalWrite(PUMP_PIN,HIGH);}}if(running&&millis()-started>=200){digitalWrite(PUMP_PIN,LOW);running=false;Serial.println("DONE,PUMP");}}
