(load (merge-pathnames "../load.lisp" *load-truename*))
(in-package :cl-tpg)

(defun bits (n)
  (map '(simple-array double-float (6))
       (lambda (i) (if (logbitp i n) 1d0 0d0)) '(5 4 3 2 1 0)))

(defun label-for (x)
  (truncate (aref x (+ 2 (truncate (+ (* 2 (aref x 0)) (aref x 1)))))))

(defun data-set ()
  (loop for n below 64 for x = (bits n) collect (cons x (label-for x))))

(defun trace-case (root i row)
  ;; Capture the bids already computed during traversal, including tied bids.
  (format t "CASE ~D ~D~%" i (cdr row))
  (let ((*on-visit*
          (lambda (team bids winner)
            (format t "TEAM ~D ~D~%" (team-id team) (learner-id winner))
            (loop for learner in (team-learners team) for value in bids
                  for action = (learner-action learner)
                  do (format t "BID ~D ~,8F ~A ~D~%"
                             (learner-id learner) value (action-type action)
                             (if (eq (action-type action) :atomic)
                                 (action-action action)
                                 (team-id (action-action action))))))))
    (format t "OUT ~D~%" (execute-team root (car row)))))

(defun run-mux (seed generations population)
  (let* ((rows (data-set))
         (root (evolve
                (lambda (team gen)
                  (declare (ignore gen))
                  (loop for (x . y) in rows count (= y (execute-team team x))))
                :seed seed :generations generations :population population
                :on-generation
                (lambda (gen team best mean)
                  (format t "GEN ~D ~D ~,3F ~{~D~^ ~}~%"
                          gen best mean (multiple-value-list (team-complexity team)))))))
    (loop for row in rows for i from 0 do (trace-case root i row))))

(apply #'run-mux (mapcar #'parse-integer (cdr sb-ext:*posix-argv*)))
