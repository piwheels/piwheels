From the host:

```
SLAVENAME=pw-slave-cp313-01

ssh $SLAVENAME "echo '$SLAVENAME' > /etc/hostname"
scp piwheels.conf $SLAVENAME:/etc/
scp deploy*.sh $SLAVENAME:
```
