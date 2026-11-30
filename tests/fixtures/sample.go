package main

import (
	"fmt"
	str "strings"
)

type Server struct{}

func (s *Server) Start() {
	s.handle()
	fmt.Println(str.ToUpper("x"))
}

func (s *Server) handle() {}

func main() {
	srv := &Server{}
	srv.Start()
}
