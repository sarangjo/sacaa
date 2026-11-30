Fill `fixes.csv` with:

```
merge,<duplicate org>,,<org to keep>, — two organizations are really the same one.
move,<instance>,,<org>, — a season is attached to the wrong organization. A new ID splits it off into its own organization.
drop,<id>,,, — test data or junk.
set,<id>,<field>,<value>, — correct one field, such as a name or a date.
```
