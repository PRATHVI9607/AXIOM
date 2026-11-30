#include <cstring>
namespace ns {
class A { public: void f(char* s) { char b[8]; strcpy(b, s); system(s); } };
}
int main(int argc, char** argv) { char buf[4]; sprintf(buf, "%s", argv[1]); // gets(x)
  return 0; }
