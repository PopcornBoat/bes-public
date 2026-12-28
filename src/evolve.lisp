(in-package :cl-tpg)

(defun evolve (score &key (observations 6) (actions 2) (population 80)
                          (generations 40) (seed 42) on-generation)
  "Maximize SCORE(team, generation). Return the final winner and score.
Re-score all parents so a task can change cases between generations."
  (check-type observations (integer 1 *))
  (check-type actions (integer 1 *))
  (check-type population (integer 4 *))
  (check-type generations (integer 1 *))
  (check-type seed (integer 0 #xffffffff))
  (let* ((*random-state* (sb-ext:seed-random-state seed))
         (*team-id-generator* (make-counter))
         (*learner-id-generator* (make-counter))
         (*num-observations* observations)
         (*num-actions* actions)
         (roots (loop repeat population collect (make-team))))
    (loop for generation from 1 to generations
          for ranked = (stable-sort
                        (loop for root in roots
                              collect (cons (funcall score root generation) root))
                        #'> :key #'car)
          for best = (first ranked)
          do (when on-generation
               (funcall on-generation generation (cdr best) (car best)
                        (/ (loop for item in ranked sum (car item)) population)))
             (when (= generation generations)
               (return (values (cdr best) (car best))))
             ;; Only new roots are edited. Older teams may be shared as subgraphs.
             (let* ((parents (mapcar #'cdr (subseq ranked 0 (floor population 4))))
                    (*targets* parents))
               (setf roots
                     (append parents
                             (loop repeat (- population (length parents))
                                   collect (mutate-team (clone-team (random-choice parents))))))))))
