package main

import (
	"os/exec"
	"database/sql"
)

type S struct{ db *sql.DB }

func (s *S) Q(name string) {
	s.db.Query("SELECT * FROM t WHERE n='" + name + "'")
	exec.Command("sh", "-c", name).Run() // exec.Command in comment
	password := "supersecret123"
	_ = password
}

func helper() { s := &S{}; s.Q("x") }
