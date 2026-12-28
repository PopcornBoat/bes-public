;; Load only sibling files, even when launched from another working directory.
(require :asdf)
(asdf:load-asd (merge-pathnames "bes-showcase.asd" *load-truename*))
(let ((*compile-verbose* nil) (*load-verbose* nil))
  (asdf:load-system "bes-showcase"))
