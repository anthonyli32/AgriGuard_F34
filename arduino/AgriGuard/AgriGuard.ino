const byte WATER_RELAY=28;   // PA6 - water pump
const byte TREAT_RELAY=29;   // PA7 - treatment pump
const bool HARDWARE_ENABLED=true;
bool armed=false,latched=false,seenPing=false;
bool water_pumping=false,treat_pumping=false;
unsigned long pingAt=0,water_at=0,treat_at=0;
unsigned long water_pulse=0,treat_pulse=0;
char buffer[64];byte used=0;bool overflow=false;
void stopAll(const char* reason){digitalWrite(WATER_RELAY,LOW);digitalWrite(TREAT_RELAY,LOW);water_pumping=false;treat_pumping=false;armed=false;latched=true;Serial.print("STOPPED,");Serial.println(reason);}
void dispatch(char* s){
 if(!strcmp(s,"PING")){pingAt=millis();seenPing=true;Serial.println("ACK,PING");return;}
 if(!strcmp(s,"STOP")){stopAll("USER");return;}
 if(!strcmp(s,"RESET")){latched=false;armed=false;Serial.println("ACK,RESET");return;}
 if(!strcmp(s,"ARM")){if(!HARDWARE_ENABLED||latched||!seenPing||millis()-pingAt>1500){Serial.println("ERR,ARM_DENIED");return;}armed=true;Serial.println("ACK,ARM");return;}
 unsigned long ms;char extra;
 if(sscanf(s,"WATER,%lu%c",&ms,&extra)==1){
  if(!armed||latched||water_pumping||treat_pumping||ms<1||ms>1000){Serial.println("ERR,WATER_DENIED");return;}
  water_at=millis();water_pulse=ms;water_pumping=true;digitalWrite(WATER_RELAY,HIGH);Serial.println("ACK,WATER");return;
 }
 if(sscanf(s,"TREAT,%lu%c",&ms,&extra)==1){
  if(!armed||latched||water_pumping||treat_pumping||ms<1||ms>1000){Serial.println("ERR,TREAT_DENIED");return;}
  treat_at=millis();treat_pulse=ms;treat_pumping=true;digitalWrite(TREAT_RELAY,HIGH);Serial.println("ACK,TREAT");return;
 }
 Serial.println("ERR,UNSUPPORTED");
}
void setup(){digitalWrite(WATER_RELAY,LOW);digitalWrite(TREAT_RELAY,LOW);pinMode(WATER_RELAY,OUTPUT);pinMode(TREAT_RELAY,OUTPUT);Serial.begin(115200);Serial.println("READY,LOCKED_DEFAULT");}
void loop(){
 unsigned long now=millis();
 if(water_pumping&&now-water_at>=water_pulse){digitalWrite(WATER_RELAY,LOW);water_pumping=false;Serial.println("DONE,WATER");}
 if(treat_pumping&&now-treat_at>=treat_pulse){digitalWrite(TREAT_RELAY,LOW);treat_pumping=false;Serial.println("DONE,TREAT");}
 if(armed&&now-pingAt>1500)stopAll("HEARTBEAT_TIMEOUT");
 byte budget=64;while(Serial.available()&&budget--){char c=Serial.read();if(c=='\r')continue;
 if(c=='\n'){if(!overflow){buffer[used]=0;dispatch(buffer);}else Serial.println("ERR,LINE_TOO_LONG");used=0;overflow=false;}
 else if(!overflow){if(used<sizeof(buffer)-1)buffer[used++]=c;else overflow=true;}}
}
