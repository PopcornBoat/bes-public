(asdf:defsystem "bes-showcase"
  :description "BES Showcase - a compact Tangled Program Graph trainer"
  :license "GPL-3.0"
  :serial t
  :pathname "src/"
  :components ((:file "config") (:file "helpers") (:file "instruction")
               (:file "program") (:file "learner") (:file "team")
               (:file "mutation") (:file "evolve")))
