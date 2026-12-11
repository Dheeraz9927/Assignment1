| query | tables read | guard's estimate | Postgres total | planned under RLS | median ms | decision |
|---|---|---|---|---|---|---|
| lookup by key | invoice_lines x1 | 10 | 10 | 10 | 0.3 | allowed |
| small table aggregate | invoices x1 | 18 | 18 | 20 | 0.4 | allowed |
| join + aggregate | invoices x1, customers x1 | 27 | 27 | 25 | 2.1 | allowed |
| one pass over lines | invoice_lines x1 | 1,641 | 1,641 | 1,497 | 21.0 | allowed |
| lines joined to invoices | invoice_lines x1, invoices x1 | 1,852 | 1,852 | 102 | 24.3 | allowed |
| window functions, read once | invoice_lines x1 | 7,792 | 7,792 | 1,556 | 78.7 | allowed |
| GROUP BY subquery joined back (read twice) | invoice_lines x2 | 4,931 | 4,931 | 2,999 | 52.0 | allowed |
| written by the agent model (qwen2.5:3b) | invoice_lines x2, invoices x1 | 153,019 | 1,439 | 3,697 | 406.1 | refused |
| one correlated subquery | invoice_lines x2 | 815,405 | 611,886 | 614,822 | 1548.2 | refused |
| nested: two correlated subqueries + IN (read 4 times) | invoice_lines x4 | 1,205,412 | 1,203,414 | 216,853 | 1773.2 | refused |
| correlated on an unindexed column | invoice_lines x2 | 4,572,442 | 3,429,353 | 4,726,541 | 4586.7 | refused |
| self-join on product (row explosion) | invoice_lines x2 | 10,900 | 10,900 | 341 | 25.4 | allowed |
