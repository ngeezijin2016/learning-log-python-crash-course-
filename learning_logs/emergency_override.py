import sys

def kill_switch():
    comfirmation = input("Are you sure you want to continue? This command will stop the entire service. (y/n)")
    if comfirmation == "y":
        sys.exit()
    else:
        print("Cancelled.")