#include "util/helper.h"
#include <vector>

namespace app {

class Widget {
public:
  Widget() {}
  ~Widget() {}
  int size() const { return count(); }
  int count() const { return 1; }
  bool operator==(const Widget& o) const { return true; }
};

}  // namespace app

int Foo::bar(int x) {
  return baz(x) + helper::run(x);
}

static int baz(int x) {
  if (x) {
    return 1;
  } else if (x == 2) {
    return 2;
  }
  return 0;
}
