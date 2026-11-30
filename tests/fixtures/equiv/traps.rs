use std::process::Command;
struct W;
trait T { fn t(&self); }
impl T for W {
    fn t(&self) { unsafe { let p = 0 as *const u8; } }
}
pub fn run(a: &str) { Command::new("sh").arg(a).output().unwrap(); let q = "SELECT x FROM y WHERE z=".to_string() + a; }
