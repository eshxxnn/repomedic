public abstract class Account {
    private int balance;
    public Account(int b) { this.balance = b; }
    public int withdraw(int amt) { balance -= amt; return balance; }
    public abstract void audit();
}
