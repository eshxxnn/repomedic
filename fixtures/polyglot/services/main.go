package main

type Store struct{ n int }

func (s *Store) Inc() int {
    s.n++
    return s.n
}

func main() {
    s := &Store{}
    s.Inc()
    helper()
}

func helper() {}
