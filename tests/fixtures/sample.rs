use crate::util::{helper, other as o};

pub struct Engine;

impl Engine {
    pub fn new() -> Self {
        Engine
    }

    pub fn run(&self) {
        self.step();
        helper();
        Engine::new();
    }

    fn step(&self) {}
}

fn main() {
    let e = Engine::new();
    e.run();
}
