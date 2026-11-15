pub struct Acc { v: i64 }
impl Acc {
    pub fn add(&mut self, x: i64) -> i64 { self.v += x; self.v }
}
pub fn twice(x: i64) -> i64 { x * 2 }
